"""A change to Colony, asked for in the chat: a plan first, then the builder's work."""

from __future__ import annotations

import json
import shutil
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx
import pytest

from colony import asked, chats, page, proposals, surgery
from colony.agents import extract_code
from colony.frontdesk import OURS, SELF, FrontDesk, Team
from colony.logs import EventLog
from colony.models import ChatMessage, Completion, TooLong
from colony.policy import PolicyViolation, check_command, locked
from colony.rewrite import Rewriter, Task
from colony.schemas import Role
from colony.scorecard import load
from colony.store import Store
from colony.studio.desk import Desk, fitting, form, text
from colony.surgery import Piece, Refused, pieces, put, reaches

SRC = Path(page.__file__).parent
PLAY = """"use strict";
// What can be done here: a lot. And more.
const pick = xs => xs[0];
let pictures = [], shown = 0;
function drawOnThing(t, x) {                       // what lives on it
  if (t.n) {
    pick(pictures);
  }
}
function close() { shown = 0; }
function load() {
  fetch("/requests").then(r => r.json());
}
"""


def page_in(folder: Path) -> Path:
    src = folder / "src/colony"
    (src / page.STATIC).mkdir(parents=True)
    (src / page.STATIC / "play.js").write_text(PLAY, encoding="utf-8")
    (src / page.STATIC / "chat.js").write_text("function send() {\n}\n", encoding="utf-8")
    return src


def draw(src: Path) -> Piece:
    return next(p for p in pieces(src, ["play.js"]) if p.name == "drawOnThing")


class Says:
    """A model that gives these replies, one after the other."""

    def __init__(self, *replies: str):
        self.replies, self.asked = list(replies), list[str]()

    def chat(self, model: str, messages: list[ChatMessage], **_: Any) -> Completion:
        self.asked.append(str(messages[-1]["content"]))
        return Completion(self.replies.pop(0), model, 1, 1, 1)


# --- the page's code ----------------------------------------------------------------------------


def test_only_functions_of_the_floor_can_be_changed(tmp_path: Path) -> None:
    src = page_in(tmp_path)
    found = {p.name: (p.first, p.last) for p in pieces(src, ["play.js", "chat.js"])}
    assert found == {"drawOnThing": (5, 9), "close": (10, 10), "load": (11, 13)}
    assert "let pictures = [], shown = 0;" in surgery.around(src, draw(src))


def test_every_function_of_the_real_page_is_found_whole() -> None:
    for name in page.FLOOR:
        text = (SRC / page.STATIC / name).read_text(encoding="utf-8")
        found = page.functions(text)
        assert len(found) == sum(x.startswith("function ") for x in text.split("\n")) > 10
        assert all(a <= b for _, a, b in found)
        assert all(b < a for (_, _, b), (_, a, _) in pairwise(found))


GOOD = """let shift = 0;
function turn() { shift += 1; }
function drawOnThing(t, x) {
  if (t.n) turn();
}"""


def test_a_function_of_the_page_is_replaced_and_the_rest_stays(tmp_path: Path) -> None:
    src = page_in(tmp_path)
    put(src, draw(src), GOOD, same=False)
    now = (src / page.STATIC / "play.js").read_text(encoding="utf-8")
    assert GOOD in now and now.startswith('"use strict";') and "function close()" in now
    assert reaches_page(PLAY, now) == []


def reaches_page(before: str, after: str) -> list[str]:
    return page.reaches(before, after)


@pytest.mark.parametrize(
    ("new", "why"),
    [
        ("function other() {\n}", "exactly once"),
        ("function drawOnThing(t) {\n}", "keep the first line"),
        ("function send() {\n}\nfunction drawOnThing(t, x) {\n}", "already in use: send"),
        ("let shown = 1;\nfunction drawOnThing(t, x) {\n}", "already in use: shown"),
        ("setInterval(load, 1);\nfunction drawOnThing(t, x) {\n}", "only, not"),
    ],
)
def test_what_may_not_go_into_the_page(tmp_path: Path, new: str, why: str) -> None:
    src = page_in(tmp_path)
    with pytest.raises(Refused, match=why):
        put(src, draw(src), new, same=False)
    assert (src / page.STATIC / "play.js").read_text(encoding="utf-8") == PLAY


@pytest.mark.parametrize(
    "line",
    ['fetch("/pause")', 'el.innerHTML = "x"', 'new Image().src = "https://a.b"', "eval(t)"],
)
def test_the_page_may_not_reach_further(line: str) -> None:
    assert page.reaches(PLAY, PLAY.replace("shown = 0; }", f"{line}; }}"))
    assert not page.reaches(PLAY, PLAY.replace("shown = 0; }", "shown = 1; }  // no fetch"))


SENT = "sendTo(w, now, [f.x, f.y], 'tinker', 2, () => { f.n = 0; });"


@pytest.mark.parametrize(
    ("line", "why"),
    [
        ("w.target = [f.x, f.y]; w.idleUntil = now + 2;", "moves nobody"),
        ('w.a.activity = "swapping";', "is lost"),
        ("setTimeout(() => { f.n = 0; }, 2000);", "another clock"),
        (SENT, ""),
        ("const t = w.target; goTo(w, [1, 2]); w.target = t;", ""),
        ('if (w.a.activity === "idle" && w.target === f) w.wandering = true;', ""),
    ],
)
def test_what_the_floor_would_silently_ignore_is_refused(line: str, why: str) -> None:
    """29 of 46 drafts made one of these. They ran without an error, and nothing happened."""
    world = (SRC / page.STATIC / "world.js").read_text(encoding="utf-8")
    first = "function think(w, now) {"
    said = "; ".join(page.misused(world, world.replace(first, f"{first}\n  {line}")))
    assert (why in said and "sendTo" in said) if why else said == ""
    assert page.misused(world, world) == []


def test_node_only_reads() -> None:
    check_command(Role.EFFICIENCY, ["node", "--check", "src/a/play.js"])
    for bad in (
        ["node", "a.js"],
        ["node", "-e", "1"],
        ["node", "--check", "../a.js"],
        ["node"],
        ["node", *locked(Path("a.js"))],
    ):
        with pytest.raises(PolicyViolation):
            check_command(Role.EFFICIENCY, bad)
    with pytest.raises(PolicyViolation):
        check_command(Role.EXECUTOR, ["node", "--check", "a.js"])


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_builder_sends_broken_page_code_back(tmp_path: Path) -> None:
    src = page_in(tmp_path)
    broken = "```js\nfunction drawOnThing(t, x) {\n  if (t.n {\n}\n```"
    model = Says(broken, f"```js\n{GOOD}\n```")
    writer = Rewriter(model, EventLog(tmp_path / "e.jsonl"), ("m",))
    assert writer.change(tmp_path, Task(draw(src), "p", "do", same=False)) == ""
    assert page.UNITS in model.asked[0]
    assert "SyntaxError" in model.asked[1] and "Python" not in model.asked[0]
    assert GOOD in (src / page.STATIC / "play.js").read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_two_functions_of_one_change_are_written_in_one_reply(tmp_path: Path) -> None:
    """Written one by one, the first set `w.swapping` and the second waited for `w.a.activity`."""
    src = page_in(tmp_path)
    file = src / page.STATIC / "play.js"
    was = file.read_text(encoding="utf-8")
    file.write_text(was + "\nfunction later(t) {\n  return t;\n}\n", encoding="utf-8")
    later = next(x for x in pieces(src, ["play.js"]) if x.name == "later")
    both = f"let turns = 0;\nfunction later(t) {{\n  turns += 1;\n  return t;\n}}\n{GOOD}"
    model = Says(f"```js\n{GOOD}\n```", f"```js\n{both}\n```")
    writer = Rewriter(model, EventLog(tmp_path / "e.jsonl"), ("m",))
    tasks = [Task(x, "p", f"do {x.name}", same=False) for x in (draw(src), later)]
    assert writer.change(tmp_path, tasks[0], "", tasks[1]) == ""
    assert "do drawOnThing" in model.asked[0] and "do later" in model.asked[0]
    assert "`function later` exactly once" in model.asked[1]
    now = file.read_text(encoding="utf-8")
    assert GOOD in now and now.count("function later(t)") == 1 and "turns += 1" in now


def test_code_in_a_js_block_is_taken_out() -> None:
    assert extract_code("Here:\n```js\nlet a = 1;\n```\nDone") == "let a = 1;\n"


# --- from the chat to the board -----------------------------------------------------------------

WHERE = {
    "title": "Rotate the art",
    "means": "Frames.",
    "files": ["play.js"],
    "words": ["ago", "short"],
}
DRAWN = "dashboard/static/play.js: drawOnThing"
LOOK = {"functions": [DRAWN]}
HOW = {
    "work": "",
    "functions": [DRAWN],
    "change": "drawOnThing shows another picture every minute.",
    "alternative": "A timer that never stops.",
    "risk": "None known.",
    "size": "small",
    "seen": "The pictures change.",
}


NO_FAULTS = {"walk": "It works.", "faults": [], "more": []}


def test_a_wish_becomes_an_accepted_plan_the_builder_can_take(tmp_path: Path) -> None:
    store, log = Store(tmp_path / "s.db"), EventLog(tmp_path / "e.jsonl")
    first = {**HOW, "change": "A first plan in which nothing ever starts it."}
    fault = {**NO_FAULTS, "faults": ["Nothing starts it."]}
    model = Says(*[json.dumps(x) for x in (WHERE, LOOK, first, fault, HOW, NO_FAULTS)])
    got = asked.take(Desk(model, log, ""), store, SRC, "change the art now and then")
    assert got.ok and "Nothing is built yet" in got.said and HOW["change"] in got.said
    assert "frame: Picture, look closer" in model.asked[0]  # what the art is called in the code
    assert DRAWN in model.asked[1]
    assert "dashboard/feed.py: ago" in model.asked[1]  # found by its words, in no file it chose
    # the code is read before it is planned. Not a line of it: a change to it once failed here
    assert "function drawOnThing" in model.asked[2] and page.UNITS in model.asked[2]
    assert "Nothing starts it." in model.asked[4]  # the critic sent the first one back
    (row,) = proposals.board(store)
    kept = proposals.load(store, row["key"])
    assert kept and kept.want == "change the art now and then"  # to plan it anew by
    assert row["problem"] == "Asked for by the user: Frames."
    assert (row["status"], row["team"], row["modules"]) == ("accepted", "asked", ["play.js"])
    proposals.report(store, "ui", [])  # another team's review doesn't close it
    assert proposals.board(store)[0]["status"] == "accepted"
    proposals.fulfilled(store, row["key"])
    assert proposals.board(store)[0]["status"] == "solved"


def test_the_search_puts_the_code_about_it_first() -> None:
    found = asked.search(SRC, ["purr", "the cat", "colony"])
    piece, lines = found[0]
    assert piece.name == "pet" and any("purr" in x for x in lines) and len(found) <= asked.HITS
    assert asked.search(SRC, ["zzxxyyqq", "a"]) == []
    assert not {p.path.rsplit("/", 1)[-1] for p, _ in found} & surgery.KEPT


def test_it_asks_again_with_less_when_it_is_too_much_to_read(tmp_path: Path) -> None:
    class Small(Says):
        def chat(self, model: str, messages: list[ChatMessage], **_: Any) -> Completion:
            if len(messages[-1]["content"]) > 500:
                request = httpx.Request("POST", "http://x")
                raise TooLong("400", request=request, response=httpx.Response(400))
            return super().chat(model, messages)

    desk = Desk(Small('{"a": "b"}'), EventLog(tmp_path / "e.jsonl"), "")
    fields = form({"a": text(9)})
    assert fitting(desk, "x", lambda n: "y" * n, fields, 9, (900, 600, 100)) == {"a": "b"}
    with pytest.raises(TooLong):
        fitting(desk, "x", lambda n: "y" * n, fields, 9, (900, 600))


def test_a_page_may_keep_an_empty_table(tmp_path: Path) -> None:
    src = page_in(tmp_path)
    put(src, draw(src), "let timers = {};  // by name\nfunction drawOnThing(t, x) {\n}", same=False)
    for more in ("let a = { b: setInterval(load, 1) };", "let a = () => {};"):
        with pytest.raises(Refused, match="only, not"):
            put(src, draw(src), f"{more}\nfunction drawOnThing(t, x) {{\n}}", same=False)


def test_the_steps_say_where_the_change_is() -> None:
    read = ["dashboard/static/world.js: think", "dashboard/static/world.js: step", DRAWN]
    steps = "1. In `think`, pick a frame. 2. In `step()`, swap it. 3. In `think`, go on."
    assert asked._places(steps, read) == read[:2]
    said = "1. In `think(w, now)`, note it on `w`. 2. In `step`, swap it."
    assert asked._places(said, read) == read[:2]
    for unclear in ("It walks there.", "In `nowhere`, do it.", steps + " In `drawOnThing`, draw."):
        assert asked._places(unclear, read) == []  # then its list counts


def test_a_second_plan_that_is_cut_off_does_not_lose_the_first(tmp_path: Path) -> None:
    class Cut(Says):
        def chat(self, model: str, messages: list[ChatMessage], **_: Any) -> Completion:
            out = super().chat(model, messages)
            return Completion(out.text, model, 1, 1, 1, truncated=out.text == "cut")

    fault = {**NO_FAULTS, "faults": ["Nothing starts it."]}
    log = EventLog(tmp_path / "e.jsonl")
    model = Cut(*[json.dumps(x) for x in (WHERE, LOOK, HOW, fault)], *["cut"] * 9)
    got = asked.plan(Desk(model, log, ""), SRC, "change the art")
    assert not isinstance(got, str) and HOW["change"] in got.design.change


def test_a_follow_up_brings_their_words_along_and_no_old_plan() -> None:
    """It copied its own plan, which had been wrong, and later took it from the summary."""
    for case in (c for c in load(("plan",)) if "earlier" in c.data):
        kept = asked.without_plans(case.data["earlier"] + case.data["request"])
        assert kept.startswith(case.data["request"])
        assert "1. In" in case.data["earlier"] and "1. In" not in kept and "Planned" not in kept
        assert kept.count("\n- ") == case.data["earlier"].count("They asked:")
    summary = chats._BEFORE.format(summary="It plans a `frame_art` list in floor/art.py.")
    turns = summary + chats._TURN.format(request="the cat\nsays meow", answer="In a.py: f: 1.")
    said = asked.without_plans(chats._SO_FAR.format(turns=turns) + "when I pet it")
    assert said.startswith("when I pet it") and "- the cat\nsays meow" in said
    assert "frame_art" not in said and "a.py" not in said
    again = chats._SO_FAR.format(turns=chats._TURN.format(request="hi", answer="x")) + "hi"
    assert asked.without_plans(again) == "hi" == asked.without_plans("hi")


def test_a_plan_that_is_no_plan_stays_off_the_board(tmp_path: Path) -> None:
    store, log = Store(tmp_path / "s.db"), EventLog(tmp_path / "e.jsonl")
    model = Says(json.dumps(WHERE), json.dumps(LOOK), json.dumps({**HOW, "change": "Do it."}))
    assert not asked.take(Desk(model, log, ""), store, SRC, "change the art").ok
    assert proposals.board(store) == []


def test_it_says_when_colony_may_not_build_it(tmp_path: Path) -> None:
    store, log = Store(tmp_path / "s.db"), EventLog(tmp_path / "e.jsonl")
    model = Says(json.dumps(WHERE), json.dumps({"functions": [asked.OTHER]}))
    got = asked.take(Desk(model, log, ""), store, SRC, "let it buy things")
    assert not got.ok and "may not change itself" in got.said
    assert proposals.board(store) == []
    assert not set(asked.files(SRC)) & surgery.KEPT


def test_a_planned_change_is_not_called_done(tmp_path: Path) -> None:
    from colony.crew import Handed

    log = EventLog(tmp_path / "e.jsonl")
    part = {"part": "rotate the art", "team": OURS, "ask": "rotate"}
    desk = Desk(Says(json.dumps({"parts": [part]})), log, "")
    teams = {
        OURS: Team("changes Colony", lambda want, _: Handed(True, "It is on the board.")),
        SELF: Team("talks", lambda want, _: Handed(True, "hi")),
    }
    front = FrontDesk(Store(tmp_path / "s.db"), desk, teams, tmp_path)
    assert front.handle("rotate the art on the floor", tmp_path).status == "planned"


def test_nothing_is_not_something_nobody_can_do(tmp_path: Path) -> None:
    parts = [{"part": "Nothing.", "team": "nobody", "ask": ""}]
    parts += [{"part": "rotate the art", "team": OURS, "ask": ""}]
    desk = Desk(Says(json.dumps({"parts": parts})), EventLog(tmp_path / "e.jsonl"), "")
    front = FrontDesk(Store(tmp_path / "s.db"), desk, {OURS: Team("x", lambda *_: None)}, tmp_path)  # type: ignore[arg-type, return-value]
    assert front.plan("rotate the art")[:2] == ([(OURS, "rotate the art")], "")


def test_python_is_still_guarded() -> None:
    assert reaches("x = 1\n", "import socket\nx = socket\n")


def test_a_plan_that_no_code_can_follow_is_refused() -> None:
    """One said to set w.a.activity, and its code was refused twelve times for doing so."""
    bad = "In `think`, the callback will temporarily set `w.a.activity` to 'tinker'."
    assert "replaces w.a" in page.misplanned(bad)[0]
    assert "undone at once" in page.misplanned("Then call `rebuild()` to show it.")[0]
    assert page.misplanned("In `think`, if w.a.activity is idle, call sendTo.") == []
