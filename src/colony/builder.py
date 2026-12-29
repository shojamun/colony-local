"""The builder: turns the plans on the board into pull requests, by itself.

Whenever Colony is idle:

1. Look after what is out there. When GitHub's tests pass and the change only moved code, it is
   merged, and Colony restarts on the new code (`update`). Any other change waits for the user.
   When the tests fail, the builder gets one more try with what they said; then
   it closes the pull request.
2. Plan: measure the code itself, so there is work even when no review found any.
3. Build the most important plan that is waiting: those the user accepted first, declined ones
   never. Local models write it (`rewrite`), another model looks for damage, and it goes to
   GitHub on a branch of its own.

It belongs to the efficiency agent (system tier). Changed code never runs on this PC: GitHub's
machines test it. A plan that didn't work out rests until its evidence
changes, or for `REST_S`.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from colony import asked, page, playtest, prompting, proposals, update
from colony.architect import code_signals, outline
from colony.github import PREFIX, GitError, PullRequest, names
from colony.logs import EventLog
from colony.playtest import Trial
from colony.proposals import Proposal, Signal
from colony.rewrite import ROLE, Rewriter, Task, kind, too_complex, when
from colony.store import Store
from colony.studio.desk import Desk, fitting, form, listed, text
from colony.surgery import KEPT, MOST_COMPLEX, Piece, pieces

LOOK_S = 150.0  # GitHub's tests take about two minutes
LOOK_DONE_S = 3600.0  # has the user merged it?
PLAN_S = 6 * 3600.0
REST_S = 7 * 24 * 3600.0  # before a plan that failed is tried again
ERROR_S = 1800.0  # GitHub can't be reached
MOST_WAITING = 5  # pull requests waiting for the user
MOST_RUNS = 6  # of GitHub's tests a day: about 1100 of the 2000 free minutes a month
FOR_WISHES = 12  # more a day for what the user asked for: they wait for it, and it is rarely much
MOST_PIECES = 2  # functions changed for one plan
PLANS = 8  # for one wish: every one that worked did so with the first draft of a new plan
ROUNDS = 3  # of writing and reviewing one plan
BROKEN_S = 24 * 3600.0  # no new builds while the tests fail without any change

KEY = "build:"
BROKEN_KEY = "builder:broken"
PLANNED_KEY = "builder:planned"
RUNS_KEY = "builder:runs"
UPKEEP = "complex-"

State = Literal["testing", "ready", "merged", "closed", "gave_up"]


class Build(BaseModel):
    """What became of one plan."""

    key: str
    title: str
    state: State
    evidence: str  # which evidence it was built from
    ts: float
    looked: float = 0.0
    branch: str = ""
    pr: int = 0
    url: str = ""
    tries: int = 1
    said: str = ""
    failed: str = ""  # the tests that failed
    commit: str = ""  # what was pushed, and so what GitHub tested
    rerun: str = ""  # the commit whose tests ran once more
    moves: bool = False  # code found that it only moves code: Colony may merge it


class Copy(Protocol):
    """`github.GitHub`, or a stand-in for tests."""

    folder: Path

    def base(self) -> str: ...
    def fresh(self, branch: str, base: str) -> None: ...
    def again(self, branch: str) -> None: ...
    def diff(self) -> str: ...
    def push(self, branch: str, title: str) -> str: ...
    def open(self, branch: str, base: str, title: str, body: str) -> str: ...
    def look(self, number: int) -> PullRequest: ...
    def why(self, pr: PullRequest) -> str: ...
    def rerun(self, failed_run: str) -> None: ...
    def ready(self, number: int) -> None: ...
    def merge(self, number: int, commit: str) -> None: ...
    def close(self, number: int, why: str) -> None: ...


def builds(store: Store) -> dict[str, Build]:
    return {
        b.key: b for raw in store.kv_prefix(KEY).values() for b in [Build.model_validate_json(raw)]
    }


def _mark(p: Proposal) -> str:
    """Changes when the evidence does. Numbers move every day, so they don't count."""
    if p.team == "asked":  # nothing is measured: asked for again, it is a new plan
        return str(p.first_seen)
    said = re.sub(r"\d+", "", "".join([p.problem, *p.evidence]))
    return hashlib.sha256(said.encode()).hexdigest()[:12]


def upkeep(found: dict[Piece, int]) -> list[Signal]:
    """A plan for each function that does too much."""
    return [
        Signal(
            f"{UPKEEP}{p.path.removesuffix('.py').replace('/', '-')}-{p.name}"[:80],
            f"Split up {p.name} in {p.path}",
            "One function decides too many things, so a change to it easily breaks something and "
            "a small model can't follow it.",
            [f"{p}: {n} paths through it"],
            f"no function with more than {MOST_COMPLEX} paths",
            min(4.0, 2 + (n - MOST_COMPLEX) / 4),
            [p.path.rsplit("/", 1)[-1]],
        )
        for p, n in found.items()
    ]


_CHOOSE = """You maintain Colony, a Python app where local AI agents build and test small jobs.
Its measurements found this problem:
{problem}
{evidence}
Fixed when: {measure}

The plan for it:
{change}

The code:
{outline}

You can rewrite at most {most} of the functions on the form, each by itself, and add helper
functions next to them. You can't add files, imports, settings, tables or pages, nor change what
a function takes.
- doable: yes if that is enough to really fix the cause. no if it needs more, or if the plan only
  hides the number
- why_not: if no, what it needs
{shows}- changes: which function, and exactly what must be different in it, for a programmer who
  sees only that function"""

_AGAIN = """
An earlier try at this was sent back:
{diff}
What the reviewer said:
{why}
"""

_SHOWS = """- shows: the floor is run for ten minutes with idle agents, and nobody clicks. What must
  be seen then, if it does what was asked for? Each thing that they named, too. Only what surely
  has to be, none if it is not of this kind
"""

_DAMAGE = """You review a change to an app before it is tested. You didn't write it. The app is in
Python, and its page in JavaScript.

It should fix:
{problem}
Task: {todo}

The change:
{diff}
{when}{ran}
Go through it line by line. What did the code do before that it no longer does, and what goes
wrong now that didn't? Moving code into helper functions is fine.
- damage: what breaks, naming the line, or an empty list. Not what the task asks for, nor style.
  happens: "for sure" only if you can say when, and someone would notice; else "in theory"
- missing: what of the problem or the task doesn't happen when this runs, or ""
- fixes: yes if what was asked for really happens when this runs, no if something is missing"""


@dataclass
class Builder:
    store: Store
    log: EventLog
    desk: Desk
    rewriter: Rewriter
    repo: Copy
    src: Path  # the running code
    measure: Callable[[Path], dict[Piece, int]] = too_complex  # of a repo
    label: str = "building an improvement to Colony"
    _not_before: float = field(default=0.0, init=False)
    _trial: Trial = field(default_factory=Trial, init=False)  # of the floor with the change

    # --- when -----------------------------------------------------------------------------------

    def due(self, now: float, idle_since: float) -> bool:
        if now < self._not_before or update.wanted(self.store):  # about to be restarted
            return False
        return bool(self._to_look_at(now)) or self._to_plan(now) or self._next(now) is not None

    def trial(self, now: float) -> str:
        """Look, plan, build. When GitHub can't be reached it waits, and nothing is lost."""
        did = []
        try:
            did += [self._look(b, now) for b in self._to_look_at(now)]
            if update.wanted(self.store):
                return "; ".join(did)
            if self._to_plan(now):
                did.append(self._plan(now))
            if p := self._next(now):
                did.append(self._build(p, now))
            return "; ".join(did) or "nothing to build"
        except GitError as e:
            self._not_before = now + ERROR_S
            self.log.emit("builder.blocked", level="warn", agent=ROLE.value, why=str(e)[:400])
            return f"can't work with GitHub now: {e}"

    def _to_look_at(self, now: float) -> list[Build]:
        wait = {"testing": LOOK_S, "ready": LOOK_DONE_S}
        every = builds(self.store).values()
        return [b for b in every if b.state in wait and now - b.looked >= wait[b.state]]

    def _to_plan(self, now: float) -> bool:
        return now - float(self.store.kv_get(PLANNED_KEY) or 0) >= PLAN_S

    def _runs(self, now: float) -> list[float]:
        return [t for t in json.loads(self.store.kv_get(RUNS_KEY) or "[]") if now - t < 86400]

    def _next(self, now: float) -> Proposal | None:
        """The plan to build now: one at a time, so changes don't get in each other's way."""
        done = builds(self.store)
        states = [b.state for b in done.values()]
        if "testing" in states or states.count("ready") >= MOST_WAITING:
            return None
        if now - float(self.store.kv_get(BROKEN_KEY) or 0) < BROKEN_S:
            return None
        todo = [
            (row["status"] != "accepted", -p.weight, p)
            for row in proposals.board(self.store)
            for p in [Proposal.model_validate({k: v for k, v in row.items() if k != "status"})]
            if row["status"] in ("open", "accepted")
            and self._may_test(p, now)
            and self._can(p)
            and self._rested(p, done.get(p.key), now)
        ]
        return min(todo, key=lambda t: t[:2])[2] if todo else None

    def _may_test(self, p: Proposal, now: float) -> bool:
        most = MOST_RUNS + (FOR_WISHES if p.team == "asked" else 0)
        return len(self._runs(now)) < most

    def _can(self, p: Proposal) -> bool:
        if p.key.startswith(prompting.KEY):  # the coach has to prove it first
            return prompting.proven(self.store, p.key) is not None
        return bool((p.design or p.key.startswith(UPKEEP)) and pieces(self.src, p.modules))

    @staticmethod
    def _rested(p: Proposal, b: Build | None, now: float) -> bool:
        if b is None or b.evidence != _mark(p):
            return b is None or b.state != "ready"
        # merged, but the problem is still measured: the next look will tell, or it didn't help
        return b.state in ("gave_up", "merged") and now - b.ts >= REST_S

    def _save(self, b: Build, **new: Any) -> Build:
        b = b.model_copy(update=new)
        self.store.kv_set(KEY + b.key, b.model_dump_json())
        self.log.emit(
            f"builder.{b.state}", agent=ROLE.value, key=b.key, title=b.title, pr=b.pr, why=b.said
        )
        return b

    # --- plan -----------------------------------------------------------------------------------

    def _plan(self, now: float) -> str:
        found = upkeep(self.measure(self.src.parent.parent))
        proposals.report(self.store, "upkeep", found)
        self.store.kv_set(PLANNED_KEY, json.dumps(now))
        p = self._next(now)
        self.log.emit(
            "builder.planned", agent=ROLE.value, found=len(found), next=p.title if p else ""
        )
        return f"planned: {len(found)} functions to split up, next: {p.title if p else 'nothing'}"

    # --- build ----------------------------------------------------------------------------------

    def _build(self, p: Proposal, now: float) -> str:
        base = self.repo.base()
        slug = re.sub(r"[^a-z0-9]+", "-", p.key.lower()).strip("-")[:40].strip("-")
        branch = f"{PREFIX}{slug}-{int(now) % 1_000_000}"
        build = Build(
            key=p.key, title=p.title, state="gave_up", evidence=_mark(p), ts=now, branch=branch
        )
        self.repo.fresh(branch, base)
        self.log.emit("builder.started", agent=ROLE.value, key=p.key, title=p.title)
        if better := prompting.proven(self.store, p.key):
            return self._reword(p, better, build, base, now)
        tasks, why = self._tasks(p)
        why = why or self._write(p, tasks)
        for _ in range(PLANS - 1 if p.team == "asked" else 0):
            if not why or p.design is None:
                break
            p = self._another(p, why)
            tasks, why = self._tasks(p)
            why = why or self._write(p, tasks)
        if why:
            self._save(build, said=why[:600])
            return f"couldn't build '{p.title}': {why[:200]}"
        commit = self.repo.push(branch, p.title)
        self._count(now)
        url = self.repo.open(branch, base, p.title, self._body(p, tasks))
        pr = int(url.rsplit("/", 1)[-1])
        moves = all(t.same for t in tasks)
        self._save(build, state="testing", pr=pr, url=url, looked=now, commit=commit, moves=moves)
        return f"opened pull request {pr}: {p.title}"

    def _another(self, p: Proposal, failed: str) -> Proposal:
        """Another plan for the same wish, from the start. Told what had failed, it held on to
        that idea: of 14 such plans none worked, and of the first ones about half did."""
        got = asked.plan(self.desk, self.repo.folder / "src/colony", p.want or p.problem)
        if isinstance(got, str):
            return p
        self.log.emit(
            "builder.replanned",
            agent=ROLE.value,
            key=p.key,
            why=failed[:900],
            plan=got.design.change[:900],
        )
        modules = list(dict.fromkeys(x.path.rsplit("/", 1)[-1] for x in got.changes))
        new = {"design": got.design, "modules": modules, "measure": got.seen}
        return p.model_copy(update=new)

    def _reword(
        self, p: Proposal, better: prompting.Proven, build: Build, base: str, now: float
    ) -> str:
        """A prompt the coach has already proven. It changes behaviour, so the user merges it."""
        try:
            prompting.put(self.repo.folder / "src/colony", better)
        except ValueError as e:
            self._save(build, said=str(e))
            return f"couldn't build '{p.title}': {e}"
        cases = "\n".join(f"- {c}" for c in better.cases)
        body = (
            f"{p.problem}\n\n## What changed\nOnly the text of `{better.prompt}`.\n\n"
            f"## Verification\nEvery test of this team, with the old and the new text in turn: "
            f"**{better.why}**.\n{cases}\n\n"
            "It changes how the agents behave, so Colony leaves the merge to you.\n\n"
            "Planned, written and tested by Colony itself with local models."
        )
        commit = self.repo.push(build.branch, p.title)
        self._count(now)
        url = self.repo.open(build.branch, base, p.title, body)
        pr = int(url.rsplit("/", 1)[-1])
        self._save(build, state="testing", pr=pr, url=url, looked=now, commit=commit)
        return f"opened pull request {pr}: {p.title}"

    def _count(self, now: float) -> None:
        self.store.kv_set(RUNS_KEY, json.dumps([*self._runs(now), now]))

    def _tasks(self, p: Proposal) -> tuple[list[Task], str]:
        src = self.repo.folder / "src/colony"
        there = {str(x): x for x in pieces(src, p.modules) if x.name not in page.HELPERS}
        if p.key.startswith(UPKEEP):
            now = self.measure(self.repo.folder)
            mine = [x for x in now if upkeep({x: now[x]})[0].key == p.key]
            return ([self._split(mine[0], now)], "") if mine else ([], "it is already fixed")
        fields = {
            "doable": {"type": "string", "enum": ["yes", "no"]},
            "why_not": text(300),
            "changes": listed(
                form({"function": {"type": "string", "enum": list(there)}, "task": text(900)}),
                1,
                MOST_PIECES,
            ),
        }
        self._trial, shows = Trial(), ""
        if any(x.is_page for x in there.values()) and playtest.can(src):
            fields["shows"] = listed({"type": "string", "enum": playtest.shows(src)}, 0, 6)
            shows = _SHOWS
        prompt = _CHOOSE.format(
            shows=shows,
            problem=p.problem,
            evidence="\n".join(p.evidence)[:1500],
            measure=p.measure,
            change=p.design.change if p.design else "",
            outline=outline(src, [m for m in p.modules if m not in KEPT])[:7000],
            most=MOST_PIECES,
        )
        said = self.desk.ask(ROLE.value, prompt, form(fields), 1500)
        if said is None:
            return [], "the plan for the change was cut off"
        if said["doable"] == "no":
            return [], f"it takes more than a local model can change: {said['why_not']}"
        self._trial.expects = playtest.promised(said.get("shows", []), p.problem)
        chosen = {c["function"]: str(c["task"]) for c in said["changes"]}
        return [Task(there[f], p.problem, todo, same=False) for f, todo in chosen.items()], ""

    def _split(self, piece: Piece, now: dict[Piece, int]) -> Task:
        count = sum(x.path == piece.path for x in now)

        def left(repo: Path) -> str:
            still = [n for x, n in self.measure(repo).items() if x.path == piece.path]
            if len(still) < count:
                return ""
            return f"a function still has {max(still)} paths, at most {MOST_COMPLEX}: move more out"

        todo = (
            f"Split it into helper functions so that none has more than {MOST_COMPLEX} paths "
            "(each if, for, while, and, or, except and case adds one)."
        )
        return Task(piece, f"It has {now[piece]} paths through it.", todo, True, left)

    def _write(self, p: Proposal, tasks: list[Task], told: str = "") -> str:
        """Makes the changes in the copy. Returns why not, or "". What is sent back is written
        again, until it fails the same way twice: 37 of 45 did, and then the plan is wrong."""
        src, why, again = self.repo.folder / "src/colony", "", ""
        before = {t.piece.path: (src / t.piece.path).read_text("utf-8") for t in tasks}
        for n in range(ROUNDS):
            last, why = why, self._draft(p, tasks, told + again)
            why = why or (self._damage(p, tasks) if any(not t.same for t in tasks) else "")
            if not why:
                return ""
            diff = self.repo.diff()  # the last one is enough
            self.log.emit(
                "builder.sent_back",
                agent=ROLE.value,
                key=p.key,
                round=n,
                why=why[:900],
                diff=diff[:6000],
            )
            again = _AGAIN.format(diff=diff[:3500], why=why[:1800])
            for path, text_ in before.items():
                (src / path).write_text(text_, encoding="utf-8", newline="\n")
            if kind(why) == kind(last):
                break
        return why

    def _draft(self, p: Proposal, tasks: list[Task], told: str) -> str:
        src = self.repo.folder / "src/colony"
        if all(t.piece.is_page for t in tasks):  # what they hand each other has to fit
            why = self.rewriter.change(self.repo.folder, tasks[0], told, *tasks[1:])
            return f"{tasks[0].piece}: {why}" if why else ""
        for t in tasks:
            fresh = {str(x): x for x in pieces(src, [t.piece.path.rsplit("/", 1)[-1]])}
            t = Task(fresh[str(t.piece)], t.problem, t.todo, t.same, t.left)
            done = self.repo.diff() if t.piece != tasks[0].piece else ""
            also = f"\nAlready changed for this:\n{done[:6000]}\n" if done else ""
            if why := self.rewriter.change(self.repo.folder, t, told + also):
                return f"{t.piece}: {why}"
        if any(not t.same for t in tasks) and p.key in {s.key for s in code_signals(src)}:
            return "the measured problem is still there"
        return ""

    def _damage(self, p: Proposal, tasks: list[Task]) -> str:
        src, trial = self.repo.folder / "src/colony", self._trial
        ran = trial.run(src, self.src) if any(t.piece.is_page for t in tasks) else ""
        if trial.wrong:  # no model has to believe that it works
            return trial.wrong
        sure = {"type": "string", "enum": ["for sure", "in theory"]}
        fields = {
            "damage": listed(form({"what": text(300), "happens": sure}), 0, 5),
            "missing": text(400),
            "fixes": {"type": "string", "enum": ["yes", "no"]},
        }
        todo, diff = "\n".join(t.todo for t in tasks), self.repo.diff()[:12000]
        told = "\n".join(when(src, t.piece) for t in tasks[:1])

        def prompt(room: int) -> str:
            return _DAMAGE.format(
                problem=p.problem, todo=todo, ran=ran, diff=diff, when=told[:room]
            )

        said = fitting(self.desk, ROLE.value, prompt, form(fields), 1400, (9000, 3000, 0))
        if said is None:
            return "the review of the change was cut off"
        fact = f"\nMeasured when it ran: {trial.seen}" if trial.seen else ""
        real = trial.damage(said["damage"])
        if trial.proven and (said["fixes"] == "yes" or (said["damage"] and not real)):
            # it had sent back three drafts that worked, one for "a redundant check"
            trial.remarks = real
            return ""
        if real:
            return "the reviewer found damage: " + "; ".join(real) + fact
        if said["fixes"] == "yes":
            return ""
        return f"the reviewer says that this is missing: {said['missing']}{fact}"

    def _body(self, p: Proposal, tasks: list[Task]) -> str:
        same = all(t.same for t in tasks)
        proof = (
            "The code should only have moved: checked that every condition, call, calculation and "
            "text is still there word for word. Their order isn't checked, only tested. The "
            "measurement above is met."
            if same
            else "A second look by a local model found no damage. Whether the number improves "
            "only shows once this is merged."
        )
        tools = "ruff and strict mypy pass."
        if any(t.piece.is_page for t in tasks):
            proof = "A second look by a local model found no damage. **Nobody has seen it yet**: "
            proof += "look at the page with it before you merge."
            proof += self._trial.told()
            tools = "The page's code is well formed."
        changed = "\n".join(f"- `{t.piece}`: {t.todo}" for t in tasks)
        evidence = "\n".join(f"- {e}" for e in p.evidence)
        return (
            f"{p.problem}\n\n{evidence}\n\nFixed when: {p.measure}\n\n"
            f"## What changed\n{changed}\n\n## Verification\n{proof} {tools} "
            "The tests run here, on GitHub.\n\n"
            f"Built by Colony itself with local models ({', '.join(self.rewriter.models)})."
        )

    # --- what became of it ----------------------------------------------------------------------

    def _look(self, b: Build, now: float) -> str:
        pr = self.repo.look(b.pr)
        if pr.state != "OPEN":
            done: State = "merged" if pr.state == "MERGED" else "closed"
            if done == "merged":
                proposals.fulfilled(self.store, b.key)
                self._merged()
            self._save(b, state=done, ts=now, said="" if done == "merged" else "you closed it")
            return f"pull request {b.pr} was {done}"
        if pr.outdated:
            why = "The code it changes has moved on. Colony builds it again."
            self.repo.close(b.pr, why)
            self._save(b, state="gave_up", ts=0.0, said=why)
            return f"closed pull request {b.pr}: outdated"
        if pr.checks == "passed" and b.moves and pr.commit == b.commit:
            if b.state == "testing":
                self.repo.ready(b.pr)
            self.repo.merge(b.pr, b.commit)
            self._merged()
            self._save(b, state="merged", ts=now, said="merged by Colony: it only moves code")
            return f"merged pull request {b.pr}"
        if b.state == "testing" and pr.checks == "passed":
            self.repo.ready(b.pr)
            self._save(b, state="ready", looked=now, said="all tests pass")
            return f"pull request {b.pr} passed all tests and waits to be merged"
        if b.state == "testing" and pr.checks == "failed":
            if b.rerun != pr.commit:  # a good change was lost to a test that fails now and then
                self.repo.rerun(pr.failed_run)
                self._count(now)
                self._save(b, looked=now, rerun=pr.commit)
                return f"pull request {b.pr}: the failed tests run once more"
            return self._mend(b, self.repo.why(pr), now)
        self.store.kv_set(KEY + b.key, b.model_copy(update={"looked": now}).model_dump_json())
        return f"pull request {b.pr}: {pr.checks if b.state == 'testing' else 'waits for you'}"

    def _merged(self) -> None:
        """The running code is old now: move to the new, and then measure again."""
        self.store.kv_set(PLANNED_KEY, "0")
        update.ask(self.store)

    def _mend(self, b: Build, failed: str, now: float) -> str:
        """One more try, knowing what the tests said. It is added to the same pull request."""
        tests = names(failed)
        if tests and any(o.failed == tests and o.key != b.key for o in builds(self.store).values()):
            return self._broken(tests, now)
        p = proposals.load(self.store, b.key)
        why = failed
        if b.tries == 1 and p and not p.key.startswith(prompting.KEY) and self._may_test(p, now):
            self.repo.fresh(b.branch, self.repo.base())
            tasks, why = self._tasks(p)
            told = f"\nAn earlier try broke these tests:\n{failed}\n"
            why = why or self._write(p, tasks, told)
            if not why:
                src = self.repo.folder / "src/colony"
                made = {t.piece.path: (src / t.piece.path).read_text("utf-8") for t in tasks}
                self.repo.again(b.branch)
                for path, code in made.items():
                    (src / path).write_text(code, encoding="utf-8", newline="\n")
                if self.repo.diff():
                    commit = self.repo.push(b.branch, "Fix what the tests found")
                    self._count(now)
                    self._save(
                        b, tries=2, looked=now, said=failed[:600], failed=tests, commit=commit
                    )
                    return f"second try at pull request {b.pr}"
                why = "the second try was the same as the first"
        self.repo.close(b.pr, f"Closed by Colony: the tests failed.\n\n```\n{failed}\n```")
        self._save(b, state="gave_up", ts=now, said=f"{why}\n{failed}"[:600], failed=tests)
        return f"closed pull request {b.pr}: the tests failed"

    def _broken(self, tests: str, now: float) -> str:
        """Two different changes failed in the same way: then it isn't the changes. Nothing is
        built for a day, and what failed for it is built again after that."""
        said = f"these tests fail without any change: {tests}"
        for o in builds(self.store).values():
            if o.failed == tests or o.state == "testing":
                self.repo.close(o.pr, f"Closed by Colony: {said}")
                self._save(o, state="gave_up", ts=0.0, said=said[:600], failed="")
        self.store.kv_set(BROKEN_KEY, json.dumps(now))
        self.log.emit("builder.blocked", level="error", agent=ROLE.value, why=said[:400])
        return said
