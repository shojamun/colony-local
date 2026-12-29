"""The builder: plans become pull requests, and what a change may never do."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from colony import asked, github, prompting, proposals, surgery, update
from colony import builder as b
from colony.api import create_app
from colony.budget import ClaudeBudget
from colony.github import GitError, GitHub, PullRequest
from colony.logs import EventLog, read_events
from colony.models import ChatMessage, Completion
from colony.policy import PolicyViolation
from colony.proposals import Design, Signal
from colony.rewrite import Rewriter, kind
from colony.store import Store
from colony.studio.desk import Desk
from colony.surgery import Piece, Refused, pieces, put, reaches

BUSY = """from __future__ import annotations


def pick(kind: str, n: int) -> str:
    \"\"\"What to do.\"\"\"
    if kind == "a" and n:
        return "one"
    if kind == "b" or n > 3:
        return "two"
    return "none"


class Shop:
    def total(self, xs: list[int]) -> int:
        out = 0
        for x in xs:
            if x > 0:
                out += x
        return out
"""
SPLIT = """def pick(kind: str, n: int) -> str:
    \"\"\"What to do.\"\"\"
    if kind == "a" and n:
        return "one"
    return _rest(kind, n)


def _rest(kind: str, n: int) -> str:
    if kind == "b" or n > 3:
        return "two"
    return "none"
"""


def code(folder: Path, name: str = "busy.py", text: str = BUSY) -> Path:
    src = folder / "src/colony"
    src.mkdir(parents=True, exist_ok=True)
    (src / name).write_text(text, encoding="utf-8")
    return src


def piece(src: Path, name: str = "pick") -> Piece:
    return next(p for p in pieces(src, ["busy.py"]) if p.name == name)


# --- one function -------------------------------------------------------------------------------


def test_a_function_is_replaced_and_the_rest_stays(tmp_path: Path) -> None:
    src = code(tmp_path)
    put(src, piece(src), SPLIT, same=True)
    now = (src / "busy.py").read_text(encoding="utf-8")
    assert "def _rest" in now and now.endswith(BUSY[BUSY.index("class Shop") :])
    assert now.startswith("from __future__")


def test_the_model_sees_what_the_file_has(tmp_path: Path) -> None:
    src = code(tmp_path, text=BUSY.replace("annotations\n", "annotations\n\nimport re as r\n", 1))
    told = surgery.around(src, piece(src))
    assert "import re as r" in told and "pick, Shop" in told


def test_a_method_keeps_its_place(tmp_path: Path) -> None:
    src = code(tmp_path)
    new = (
        "def total(self, xs: list[int]) -> int:\n    out = 0\n    for x in xs:\n"
        "        if x > 0:\n            out += x\n    return out\n"
    )
    put(src, piece(src, "Shop.total"), new, same=True)
    assert (src / "busy.py").read_text(encoding="utf-8") == BUSY


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        ("n > 3", "n >= 3", "exactly what it did"),  # looks right, isn't
        ('kind == "a" and n:', 'kind == "a" and n is not None:', "exactly what it did"),
        ('return "none"', 'return "nothing"', "exactly what it did"),
        ('kind: str, n: int) -> str:\n    "', 'kind: str) -> str:\n    "', "first line"),
        ("def _rest", "import os\n\n\ndef _rest", "functions only"),
        ("def _rest", "def _rest(:", "valid Python"),
        ("def pick", "def choose", "exactly once"),
        ('    if kind == "b"', '    def _in() -> None: ...\n\n    if kind == "b"', "not inside it"),
    ],
)
def test_a_changed_meaning_is_refused(tmp_path: Path, old: str, new: str, why: str) -> None:
    src = code(tmp_path)
    with pytest.raises(Refused, match=why):
        put(src, piece(src), SPLIT.replace(old, new, 1), same=True)
    assert (src / "busy.py").read_text(encoding="utf-8") == BUSY


def test_looking_at_what_a_helper_gave_back_is_no_change(tmp_path: Path) -> None:
    src = code(tmp_path)
    new = """def pick(kind: str, n: int) -> str:
    if (got := _first(kind, n)) is not None:
        return got
    if kind == "b" or n > 3:
        return "two"
    return "none"


def _first(kind: str, n: int) -> str | None:
    if kind == "a" and n:
        return "one"
    return None
"""
    put(src, piece(src), new, same=True)


@pytest.mark.parametrize(
    ("after", "said"),
    [
        ("import subprocess\n\ndef f(): ...", "imports something new: subprocess"),
        ("def f():\n    open('x')", "`open`"),
        ("def f(p):\n    p.unlink()", "`unlink`"),
        ("def f():\n    return ().__class__", "`__class__`"),
        ("def f(): ...", "leaves out a check: `check_path`"),
    ],
)
def test_a_change_may_not_reach_further_than_the_code_did(after: str, said: str) -> None:
    before = "def f(p):\n    check_path(p)"
    keep = "" if "check_path" in said else "\n\ndef g(p):\n    check_path(p)"
    assert said in "; ".join(reaches(before, after + keep))
    assert reaches(before, before + "\n\nimport re\n") == []


def test_what_holds_colony_back_cannot_be_rewritten() -> None:
    src = Path(surgery.__file__).parent
    every = [p.name for p in src.rglob("*.py")]
    open_to_change = {p.path for p in pieces(src, every)}
    assert "failures.py" in open_to_change
    assert not {Path(p).name for p in open_to_change} & surgery.KEPT
    assert set(every) >= surgery.KEPT  # a renamed file must not drop out unnoticed
    guarded = [
        p.name
        for p in src.rglob("*.py")
        if "def check_" in p.read_text(encoding="utf-8") and p.name in ("policy.py", "sandbox.py")
    ]
    assert set(guarded) <= surgery.KEPT and len(guarded) == 2


# --- git and GitHub -----------------------------------------------------------------------------


def git(cwd: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@localhost"]
    out = subprocess.run(["git", *who, *args], cwd=cwd, check=True, capture_output=True, text=True)
    return out.stdout.strip()


def test_a_branch_reaches_the_repo_and_the_checkout_is_left_alone(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q", "--bare", "far.git")
    mine = tmp_path / "mine"
    code(mine)
    git(mine, "init", "-q", "-b", "work")
    git(mine, "add", ".")
    git(mine, "commit", "-q", "-m", "start")
    git(mine, "remote", "add", "origin", (tmp_path / "far.git").as_posix())
    git(mine, "push", "-q", "origin", "work")
    hub = GitHub(tmp_path / "copy", mine)
    assert hub.base() == "work"
    for branch in ("colony/one", "colony/two"):  # the copy is used again
        hub.fresh(branch, "work")
        src = hub.folder / "src/colony"
        put(src, piece(src), SPLIT, same=True)
        assert "_rest" in hub.diff()
        hub.push(branch, "Split up pick")
    assert "_rest" in git(tmp_path / "far.git", "show", "colony/two:src/colony/busy.py")
    assert git(tmp_path / "far.git", "log", "-1", "--format=%an", "colony/two") == "Colony"
    assert git(mine, "status", "--porcelain") == "" and "_rest" not in git(mine, "show", "work")
    hub.again("colony/one")
    assert "_rest" in (hub.folder / "src/colony/busy.py").read_text(encoding="utf-8")
    with pytest.raises(PolicyViolation):
        hub.push("work", "x")


def test_what_githubs_tests_say() -> None:
    ok = {"status": "COMPLETED", "conclusion": "SUCCESS"}
    url = "https://github.com/x/y/actions/runs/123/job/9"
    bad = {"status": "COMPLETED", "conclusion": "FAILURE", "detailsUrl": url}
    busy = {"status": "IN_PROGRESS", "conclusion": ""}
    assert github.checks([]) == ("running", "")
    assert github.checks([ok, busy]) == ("running", "")
    assert github.checks([bad, busy]) == ("running", "")
    assert github.checks([ok, ok]) == ("passed", "")
    assert github.checks([ok, bad]) == ("failed", "123")
    log = "test\tRun\t2026-12-20T15:33:54.1Z E   assert 1 == 2\nx\ty\t2026-12-20T15:33:54.1Z ok"
    assert github.what_failed(log) == "E   assert 1 == 2"


# --- the whole way ------------------------------------------------------------------------------


class Hub:
    """GitHub, as a folder."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.did = folder, list[str]()
        self.now = PullRequest(7, "OPEN", "running", commit="c1")
        self.down = False

    def base(self) -> str:
        if self.down:
            raise GitError("no network")
        return "work"

    def fresh(self, branch: str, base: str) -> None:
        code(self.folder)

    def again(self, branch: str) -> None:
        code(self.folder)

    def diff(self) -> str:
        now = (self.folder / "src/colony/busy.py").read_text(encoding="utf-8")
        return "" if now == BUSY else now

    def push(self, branch: str, title: str) -> str:
        self.did.append(f"push {branch.split('/')[0]}")
        return f"c{self.did.count('push colony')}"

    def merge(self, number: int, commit: str) -> None:
        self.did.append(f"merge {commit}")

    def open(self, branch: str, base: str, title: str, body: str) -> str:
        self.did.append(f"open {base}")
        self.body = body
        return "https://github.com/x/y/pull/7"

    def look(self, number: int) -> PullRequest:
        return self.now

    def why(self, pr: PullRequest) -> str:
        return "E   assert 1 == 2"

    def rerun(self, failed_run: str) -> None:
        self.did.append(f"rerun {failed_run}")

    def ready(self, number: int) -> None:
        self.did.append("ready")

    def close(self, number: int, why: str) -> None:
        self.did.append("close")


class Model:
    def __init__(self, *replies: str | dict[str, Any]) -> None:
        self.replies, self.asked = list(replies), list[str]()

    def chat(self, model: str, messages: list[ChatMessage], **_: object) -> Completion:
        self.asked.append(messages[-1]["content"])
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return Completion(r if isinstance(r, str) else json.dumps(r), model, 1, 1, 1)


def measured(repo: Path) -> dict[Piece, int]:
    src = repo / "src/colony"
    if "_rest" in (src / "busy.py").read_text(encoding="utf-8"):
        return {}
    return {piece(src): 14}


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """ruff and mypy have their own tests, and the copy here isn't a whole repo."""
    monkeypatch.setattr("colony.rewrite.tool", lambda repo, args: (True, ""))


def make(tmp_path: Path, store: Store, log: EventLog, model: Model) -> tuple[b.Builder, Hub]:
    hub = Hub(tmp_path / "copy")
    it = b.Builder(
        store=store,
        log=log,
        desk=Desk(model, log, ""),
        rewriter=Rewriter(model, log, ("one", "two")),
        repo=hub,
        src=code(tmp_path / "mine"),
        measure=measured,
    )
    return it, hub


def state(store: Store) -> str:
    return next(iter(b.builds(store).values())).state


@pytest.mark.usefixtures("quick")
def test_with_nobody_there_it_plans_builds_and_hands_over(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    it, hub = make(tmp_path, store, log, Model("no code", f"```python\n{SPLIT}```"))
    now = 1_000_000.0
    assert it.due(now, 0)
    said = it.trial(now)
    assert "next: Split up pick" in said and "opened pull request 7" in said
    assert hub.did == ["push colony", "open work"] and "The tests run here, on GitHub" in hub.body
    assert not it.due(now + 60, 0)  # one at a time, and GitHub needs a while
    later = now + b.LOOK_S
    assert it.due(later, 0) and "running" in it.trial(later)
    hub.now = PullRequest(7, "OPEN", "passed", commit="c1")
    later += b.LOOK_S
    assert it.due(later, 0) and it.trial(later) == "merged pull request 7"
    assert hub.did[-2:] == ["ready", "merge c1"] and state(store) == "merged"
    assert update.wanted(store) and not it.due(later + 9e6, 0)  # first the restart
    names = [e["event"] for e in read_events(log.path)[0] if e["event"].startswith("builder.")]
    did = ["planned", "started", "draft", "draft", "testing", "merged"]
    assert names == [f"builder.{d}" for d in did]


@pytest.mark.usefixtures("quick")
def test_failed_tests_give_one_more_try_and_then_it_is_closed(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    other = SPLIT.replace("_rest", "_rest_of_it")
    model = Model(SPLIT, other)
    it, hub = make(tmp_path, store, log, model)
    now = 1_000_000.0
    it.trial(now)
    hub.now = PullRequest(7, "OPEN", "failed", "1")
    now += b.LOOK_S
    assert "second try" in it.trial(now) and "assert 1 == 2" in model.asked[-1]
    assert hub.did.count("push colony") == 2 and hub.did.count("open work") == 1
    now += b.LOOK_S
    assert "closed" in it.trial(now) and hub.did[-1] == "close"
    assert state(store) == "gave_up"
    assert it._next(now + 3600) is None  # it rests
    assert it._next(now + b.REST_S) is not None


@pytest.mark.usefixtures("quick")
def test_tests_that_fail_run_once_more_before_the_change_is_blamed(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    """The first good answer to a wish was closed for a test of the log's clock."""
    it, hub = make(tmp_path, store, log, Model(SPLIT))
    it.trial(1e6)
    hub.now = PullRequest(7, "OPEN", "failed", "1", commit="c1")
    assert "once more" in it.trial(1e6 + b.LOOK_S) and hub.did[-1] == "rerun 1"
    assert state(store) == "testing"
    it.trial(1e6 + 2 * b.LOOK_S)  # failed again: now it is the change
    assert hub.did[-2:] == ["rerun 1", "push colony"] and state(store) == "testing"


@pytest.mark.usefixtures("quick")
def test_an_outdated_pull_request_is_built_again(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    it, hub = make(tmp_path, store, log, Model(SPLIT))
    now = 1_000_000.0
    it.trial(now)
    hub.now = PullRequest(7, "OPEN", "passed", outdated=True)
    said = it.trial(now + b.LOOK_S)
    assert "outdated" in said and "opened pull request" in said
    assert hub.did[-3:] == ["close", "push colony", "open work"]


@pytest.mark.usefixtures("quick")
def test_a_change_nobody_can_get_right_never_leaves_the_pc(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    it, hub = make(tmp_path, store, log, Model(SPLIT.replace("n > 3", "n > 4")))
    assert "couldn't build" in it.trial(1e6) and hub.did == []
    assert hub.diff() == ""


DESIGN = Design(
    change="In busy.py make pick() say two for more than four.",
    alternative="Leave it as it is, wrong.",
    risk="None at all.",
    size="small",
)
NEW = SPLIT.replace("n > 3", "n > 4")
CHOICE = {
    "doable": "yes",
    "why_not": "",
    "changes": [{"function": "busy.py: pick", "task": "n > 4"}],
}

FINE = {"damage": [], "missing": "", "fixes": "yes"}


def damaged(happens: str) -> dict[str, Any]:
    return {**FINE, "damage": [{"what": "loses case b", "happens": happens}]}


def plan(store: Store, key: str = "k", weight: float = 9) -> None:
    s = Signal(key, f"Plan {key}", "Too few.", ["3 of 9"], "4 of 9", weight, ["busy.py"])
    proposals.report(store, "architecture", [s])
    proposals.set_design(store, key, DESIGN)


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(
    ("replies", "said"),
    [
        ([CHOICE, NEW, FINE], "opened"),
        ([CHOICE, *[NEW, damaged("for sure")] * 2], "loses case b"),
        ([CHOICE, NEW, damaged("in theory")], "opened"),  # it sent every draft back for a maybe
        ([CHOICE, NEW, damaged("for sure"), NEW, FINE], "opened"),  # better the second time
        ([CHOICE, *[NEW, {**FINE, "missing": "case c", "fixes": "no"}] * 2], "case c"),
        ([{**CHOICE, "doable": "no", "why_not": "a new page"}], "a new page"),
    ],
)
def test_a_plan_that_changes_behaviour_is_looked_at_twice(
    tmp_path: Path, store: Store, log: EventLog, replies: list[Any], said: str
) -> None:
    it, _ = make(tmp_path, store, log, Model(*replies))
    plan(store)
    assert said in it.trial(1e6)


def test_the_same_failure_is_told_from_another_one() -> None:
    ran = "it ran, and this didn't happen: {}.\nDifferent from before: agents stopped {} times"
    assert kind(ran.format("a; b", 4)) == kind(ran.format("b; a", 31))
    assert kind(ran.format("a; b", 4)) != kind(ran.format("a", 4)) != kind("") == ""
    page_ = "dashboard/static/world.js: {}: 1 frames were empty"
    assert kind(page_.format("think")) == kind(page_.format("step"))


def test_a_remark_does_not_stop_what_was_seen_to_work(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    it, hub = make(tmp_path, store, log, Model(damaged("for sure")))
    hub.fresh("", "")
    it._trial.proven = True
    plan(store)
    p = proposals.load(store, "k")
    assert p and it._damage(p, []) == "" and it._trial.remarks == ["loses case b"]


@pytest.mark.usefixtures("quick")
def test_a_wish_that_failed_is_planned_anew_from_the_users_words(
    tmp_path: Path, store: Store, log: EventLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Told what had failed, the planner held on to it: of 14 such plans none worked."""
    wants = list[str]()

    def again(desk: Desk, src: Path, want: str) -> asked.Planned:
        wants.append(want)
        change = DESIGN.model_copy(update={"change": "Another idea altogether. " * 3})
        return asked.Planned("t", "m", [piece(src)], change, "4 of 9")

    monkeypatch.setattr(asked, "plan", again)
    no = {**CHOICE, "doable": "no", "why_not": "a new page"}
    it, _ = make(tmp_path, store, log, Model(no, no, CHOICE, NEW, FINE))
    wish = Signal("asked-1", "A wish", "Asked for: more", [], "m", 10, ["busy.py"])
    proposals.wish(store, log, wish, DESIGN, "more, please")
    assert "opened" in it.trial(1e6) and wants == ["more, please"] * 2


def test_what_is_built_first(tmp_path: Path, store: Store, log: EventLog) -> None:
    it, _ = make(tmp_path, store, log, Model(SPLIT))
    it._plan(1e6)
    plan(store)
    small = "complex-busy-pick"
    assert (p := it._next(1e6)) and p.key == "k"
    proposals.decide(store, log, small, "accepted")
    assert (p := it._next(1e6)) and p.key == small  # the user's wish goes first
    proposals.decide(store, log, small, "declined")
    proposals.decide(store, log, "k", "declined")
    assert it._next(1e6) is None
    proposals.decide(store, log, "k", "open")
    store.kv_set(b.RUNS_KEY, json.dumps([1e6] * b.MOST_RUNS))
    assert it._next(1e6 + 60) is None  # GitHub's free minutes are limited
    # its own upkeep had used them all, and what the user asked for waited seven hours
    design = Design(change="x" * 50, alternative="y" * 20, risk="z" * 20, size="small")
    wish = Signal("asked-1", "A wish", "p", [], "m", 10, ["busy.py"])
    proposals.wish(store, log, wish, design)
    got = it._next(1e6 + 60)
    assert got and got.key == "asked-1"
    tried = b.Build(key="asked-1", title="A wish", state="gave_up", evidence=b._mark(got), ts=1e6)
    store.kv_set(b.KEY + "asked-1", tried.model_dump_json())
    assert it._next(1e6 + 60) is None
    store.clock = lambda: 1e6 + 50
    proposals.wish(store, log, wish, design)  # asked for again: it doesn't rest for a week
    got = it._next(1e6 + 60)
    assert got and got.key == "asked-1"
    store.kv_set(b.RUNS_KEY, json.dumps([1e6] * (b.MOST_RUNS + b.FOR_WISHES)))
    assert it._next(1e6 + 60) is None
    assert it._next(1e6 + 90_000) is not None


@pytest.mark.usefixtures("quick")
def test_without_github_it_waits_and_loses_nothing(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    it, hub = make(tmp_path, store, log, Model(SPLIT))
    hub.down = True
    assert "can't work with GitHub" in it.trial(1e6)
    assert not it.due(1e6 + 60, 0)
    hub.down = False
    assert it.due(1e6 + b.ERROR_S, 0) and "opened" in it.trial(1e6 + b.ERROR_S)


@pytest.mark.usefixtures("quick")
def test_only_the_tested_commit_is_merged(tmp_path: Path, store: Store, log: EventLog) -> None:
    it, hub = make(tmp_path, store, log, Model(SPLIT))
    it.trial(1e6)
    hub.now = PullRequest(7, "OPEN", "passed", commit="somebody else's")
    assert "waits to be merged" in it.trial(1e6 + b.LOOK_S)
    assert not any(d.startswith("merge") for d in hub.did)


@pytest.mark.usefixtures("quick")
def test_a_change_of_behaviour_is_left_to_the_user(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    it, hub = make(tmp_path, store, log, Model(CHOICE, NEW, {"damage": [], "fixes": "yes"}))
    plan(store)
    it.trial(1e6)
    hub.now = PullRequest(7, "OPEN", "passed", commit="c1")
    assert "waits to be merged" in it.trial(1e6 + b.LOOK_S)
    assert it.repo is hub and hub.did[-1] != "merge c1" and "merge c1" not in hub.did
    hub.now = PullRequest(7, "MERGED", "passed", commit="c1")  # the user did
    it.trial(1e6 + b.LOOK_S + b.LOOK_DONE_S)
    assert b.builds(store)["k"].state == "merged" and update.wanted(store)


@pytest.mark.usefixtures("quick")
def test_the_same_failure_twice_is_not_the_changes_fault(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    it, hub = make(tmp_path, store, log, Model(SPLIT))
    hub.why = lambda pr: "FAILED tests/test_web.py::test_x - IndexError"  # type: ignore[method-assign]
    done = b.Build(key="other", title="", state="gave_up", evidence="", ts=1e6, pr=3)
    store.kv_set(
        b.KEY + "other",
        done.model_copy(update={"failed": "tests/test_web.py::test_x"}).model_dump_json(),
    )
    it.trial(1e6)
    hub.now = PullRequest(7, "OPEN", "failed", "1")
    now = 1e6 + b.LOOK_S
    assert "fail without any change: tests/test_web.py::test_x" in it.trial(now)
    assert not it.due(now + 3600, 0)
    assert it._next(now + b.BROKEN_S) is not None  # and then the good change gets its chance


def test_the_plans_page_says_what_colony_can_and_cannot_build(store: Store, log: EventLog) -> None:
    made = [
        Signal(k, k, "p", ["e"], "m", 5, [f])
        for k, f in (("py", "failures.py"), ("page", "index.html"), ("rules", "policy.py"))
    ]
    proposals.report(store, "ui", made)
    done = b.Build(key="py", title="", state="ready", evidence="", ts=1, pr=7)
    store.kv_set(b.KEY + "py", done.model_dump_json())
    with TestClient(create_app(store, ClaudeBudget(store), log)) as c:
        rows = {p["key"]: p for p in c.get("/proposals").json()["proposals"]}
    assert {k: r["can_build"] for k, r in rows.items()} == {
        "py": True,
        "page": False,
        "rules": False,
    }
    assert rows["py"]["build"]["state"] == "ready" and rows["page"]["build"] is None


@pytest.mark.usefixtures("quick")
def test_a_prompt_is_built_once_it_is_proven_and_the_user_merges_it(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    it, hub = make(tmp_path, store, log, Model())
    s = Signal("ai-x-1", "Say it last", "It is read first.", ["1 of 9"], "more", 8, ["crew.py"])
    proposals.report(store, "ai", [s])
    assert it._next(1e6) is None  # nothing is proven yet
    code(hub.folder, "crew.py", '_SPLIT = """old\ntext"""\n')
    better = prompting.Proven(
        "crew._SPLIT", "old\ntext", "new\ntext", "5 cases better", ["a: x"], 1.0
    )
    prompting.keep(store, "ai-x-1", better)
    assert "opened" in it.trial(1e6)
    assert 'new\ntext"""' in (hub.folder / "src/colony/crew.py").read_text("utf-8")
    assert not b.builds(store)["ai-x-1"].moves
