"""The company at work: strategy, drafts, the gate, the lead's review and the decision."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from colony import art_direction, art_gate, improve, memory, planner
from colony.floor import art
from colony.logs import EventLog, read_events
from colony.models import ChatMessage, Completion
from colony.store import Store

COLORS = art.default_palette().colors
GOOD = {"idea": "neon", "colors": {**COLORS, "accent": "#ff4fa0"}}
BROKEN = {"idea": "fog", "colors": {**COLORS, "void": "#808080"}}
NOTES = ["warmer lamps", "more contrast on the floor"]


class Studio:
    """A scripted model: it plays whoever the reply's form is for."""

    def __init__(
        self,
        drafts: list[Any],
        lead: list[bool] | None = None,
        score: int = 8,
        assignments: list[str] | None = None,
    ) -> None:
        self.drafts, self.lead, self.score = drafts, lead or [], score
        self.assignments = assignments or ["palette"]
        self.calls: list[str] = []
        self.prompts: dict[str, list[str]] = {}
        self.pictures: dict[str, int] = {}

    def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 512,
        temperature: float = 0.0,
        schema: dict[str, Any] | None = None,
    ) -> Completion:
        asked = (schema or {}).get("properties", {})
        reply: Any
        if "assignments" in asked:
            who = "manager"
            jobs = [
                {
                    "slot": s,
                    "where": ["accent"],
                    "change": "make lighter",
                    "detail": f"a neon {s}",
                    "done_when": "pink stands out",
                }
                for s in self.assignments
            ]
            reply = {"theme": "neon night", "assignments": jobs}
        elif "idea" in asked:
            who, reply = "worker", self.drafts.pop(0)
        elif "meets_order" in asked:
            who = "lead"
            ok = self.lead.pop(0) if self.lead else True
            reply = {
                "sees": "pink",
                "meets_order": ok,
                "clean": True,
                "one_of_the_set": True,
                "fixes": [
                    {
                        "where": ["accent"],
                        "change": "make more saturated",
                        "detail": "make the pink brighter",
                    }
                ],
                "report": "a neon palette, clean",
            }
        elif "score_a" in asked:
            who = "critic"
            new_is_b = self.calls.count("critic") % 2 == 0  # shown second, then first
            a, b = (5, self.score) if new_is_b else (self.score, 5)
            reply = {"compare": "x", "score_a": a, "score_b": b, "notes": NOTES}
        else:
            who = "reporter"
            reply = {"summary": "Done.", "went_well": ["x"], "went_wrong": ["y"], "next": ["z"]}
        self.calls.append(who)
        self.prompts.setdefault(who, []).append(messages[-1]["content"])
        self.pictures[who] = len(messages[-1].get("images", []))
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return Completion(text, model, 10, 20, 5)


def _plan(store: Store, home: Path, studio: Any, **kw: Any) -> planner.Director:
    log = EventLog(home / "logs" / "events.jsonl")
    kw = {"goal": "moody", "slots": ["palette"], "rounds": 1, **kw}
    return planner.Director(store=store, log=log, client=studio, home=home, **kw)


def _events(home: Path, prefix: str = "plan.") -> list[str]:
    events, _ = read_events(home / "logs" / "events.jsonl")
    return [e["event"] for e in events if e["event"].startswith(prefix)]


# --- the gate ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("slot", "data", "reason"),
    [
        ("palette", {"colors": {"void": "#808080"}}, "breaks the art contract"),
        ("palette", {"colors": dict.fromkeys(COLORS, "#777777")}, "breaks the art contract"),
        ("palette", {"colors": {"accent": "#777777", "glow": "#dddddd"}}, "worse than"),
        ("palette", {"colors": {}}, "changes nothing"),
    ],
)
def test_the_gate_says_why(slot: str, data: dict[str, Any], reason: str) -> None:
    got, err = art_gate.check(slot, data, art.default_art())
    assert got is None and reason in err


def test_the_gate_merges_with_the_art_in_use() -> None:
    got, err = art_gate.check("palette", {"colors": {"accent": "#ff4fa0"}}, art.default_art())
    assert err == "" and got is not None
    assert got.palette.colors == {**COLORS, "accent": "#ff4fa0"}


# --- the flow ---------------------------------------------------------------------------------


def test_a_round_goes_from_strategy_to_adoption(tmp_path: Path, store: Store) -> None:
    studio = Studio([BROKEN, GOOD])  # the first draft breaks a rule
    alive: list[bool] = []
    chat = studio.chat

    def watched(*a: Any, **kw: Any) -> Completion:
        alive.append(improve.plan_alive(store))
        return chat(*a, **kw)

    studio.chat = watched  # type: ignore[method-assign]
    path = _plan(store, tmp_path, studio).run()
    assert studio.calls == [
        "manager",
        "worker",
        "worker",
        "lead",
        "critic",
        "critic",
        "reporter",
    ]
    assert alive[1] and not improve.plan_alive(store)  # the idle loop sees it, then not
    assert art.load(tmp_path / "art").palette.colors["accent"] == "#ff4fa0"
    assert _events(tmp_path) == [
        "plan.started",
        "plan.standup",
        "plan.strategy",
        "plan.proposed",
        "plan.rejected",
        "plan.proposed",
        "plan.accepted",
        "plan.reviewed",
        "plan.adopted",
        "plan.finished",
    ]
    r = json.loads(path.read_text(encoding="utf-8"))
    assert r["art_direction"]["adopted"] == {"palette": [1]}
    assert r["art_direction"]["notes"]["palette"] == NOTES
    assert r["headline"]["jobs"] == 1 and r["headline"]["done"] == 1


def test_everyone_gets_what_they_decide_on_and_no_more(tmp_path: Path, store: Store) -> None:
    studio = Studio([BROKEN, GOOD])
    _plan(store, tmp_path, studio, slots=["palette", "tiles"]).run()
    [manager], [first, second] = studio.prompts["manager"], studio.prompts["worker"]
    assert "- tiles" in manager and "luminance" not in manager.lower()  # strategy, not rules
    assert "a neon palette" in first and "neon night" in first and "tiles" not in first
    assert "near black" in second  # the gate's own words come back
    [lead], [critic, _] = studio.prompts["lead"], studio.prompts["critic"]
    assert "a neon palette" in lead and "pink stands out" in lead
    assert all(art_direction.WHAT["palette"] in p for p in (manager, lead))  # what can be asked
    assert "candidate" not in critic and "neon" not in critic  # judged blind
    assert studio.pictures["manager"] == studio.pictures["lead"] == studio.pictures["critic"] == 1
    assert "moody" in manager and "moody" in first and "moody" in lead and "moody" in critic


def test_a_lead_sends_work_back_with_feedback(tmp_path: Path, store: Store) -> None:
    studio = Studio([GOOD, GOOD], lead=[False, True])
    d = _plan(store, tmp_path, studio)
    d.run()
    assert "make the pink brighter" in studio.prompts["worker"][1]
    assert "make the pink brighter" in studio.prompts["lead"][1]  # and it remembers what it asked
    assert '"idea":"neon"' in studio.prompts["worker"][1]  # it revises its own draft
    assert "plan.returned" in _events(tmp_path) and d.states["palette"].adopted == [1]


def test_a_broken_revision_does_not_lose_what_the_lead_asked(tmp_path: Path, store: Store) -> None:
    studio = Studio([GOOD, BROKEN, GOOD], lead=[False, True])
    _plan(store, tmp_path, studio).run()
    last = studio.prompts["worker"][2]
    assert "near black" in last and "make the pink brighter" in last
    events, _ = read_events(tmp_path / "logs" / "events.jsonl")
    drafts = {e["agent"] for e in events if e["event"] in ("plan.proposed", "plan.rejected")}
    assert drafts == {"executor"}  # the worker's drafts, not the manager's


def test_work_a_lead_never_accepts_stops_there(tmp_path: Path, store: Store) -> None:
    studio = Studio([GOOD] * 9, lead=[False] * 9)
    _plan(store, tmp_path, studio).run()
    assert studio.calls.count("worker") == planner.SEND_BACKS + 1 and "critic" not in studio.calls
    [entry] = memory.recall(store, "palette")
    assert entry["by"] == "art_director" and "make the pink brighter" in entry["reason"]
    assert not (tmp_path / "art" / "palette.json").exists()


def test_drafts_that_keep_breaking_rules_reach_nobody(tmp_path: Path, store: Store) -> None:
    studio = Studio(["{cut off", *[BROKEN] * 9])
    _plan(store, tmp_path, studio).run()
    assert studio.calls.count("worker") == planner.DRAFTS and "lead" not in studio.calls
    assert "cut off" in studio.prompts["worker"][1]


def test_the_manager_hears_the_numbers_and_one_line_per_slot(tmp_path: Path, store: Store) -> None:
    eff = {
        "window_min": 30,
        "rates": {"gate_rejections": 0.7},
        "alerts": [{"text": "gate rejections are 70%"}],
    }
    store.kv_set("efficiency:latest", json.dumps(eff))
    studio = Studio([GOOD], score=3)
    _plan(store, tmp_path, studio).run()
    assert "gate rejections are 70%" in studio.prompts["manager"][0]
    assert "not worked on yet" in studio.prompts["manager"][0]

    later = Studio([GOOD])
    _plan(store, tmp_path, later).run()
    [line] = [x for x in later.prompts["manager"][0].splitlines() if x.startswith("- palette")]
    assert "kept the art in use" in line and "a neon palette" in line and NOTES[-1] in line
    assert "score 3" in line and "(5 vs 3)" in line
    assert NOTES[0] in later.prompts["worker"][0]  # the reviewer's notes reach the worker
    assert "Your past scores for this slot" in later.prompts["critic"][0]
    assert memory.recall(store, "palette")[0]["outcome"] == "adopted"


def test_a_stopped_plan_resumes_where_it_was(tmp_path: Path, store: Store) -> None:
    """Stopped during the second assignment: the strategy and the first one stay done."""

    class Stopped(Studio):
        def chat(self, *a: Any, **kw: Any) -> Completion:
            if "critic" in self.calls and "idea" in (kw.get("schema") or {})["properties"]:
                raise KeyboardInterrupt  # the user stopped the run, or the PC went to sleep
            return super().chat(*a, **kw)

    both = ["palette", "tiles"]
    with pytest.raises(KeyboardInterrupt):
        _plan(store, tmp_path, Stopped([GOOD], assignments=both), slots=both).run()
    saved = planner.Director.saved_plan(tmp_path)
    assert saved and saved["decided"] == ["palette"]
    assert _events(tmp_path, "worker.") == [
        "worker.started",
        "worker.claimed",
        "worker.finished",
        "worker.claimed",
        "worker.stopped",
    ]

    studio = Studio(["{"] * 9)
    again = _plan(store, tmp_path, studio, goal="other", slots=["idle"])
    again.run(resume=True)
    assert "manager" not in studio.calls and "a neon tiles" in studio.prompts["worker"][0]
    assert again.goal == "moody" and again.states["palette"].adopted == [1]
    assert planner.Director.saved_plan(tmp_path) is None


def test_a_strategy_that_was_cut_off_still_gives_everyone_work(log: EventLog) -> None:
    class Cut:
        def chat(self, model: str, messages: list[ChatMessage], **_: Any) -> Completion:
            return Completion('{"theme": "ne', model, 1, 1, 1)

    desk = art_direction.Desk(Cut(), log, "goal")
    plan = art_direction.strategy(desk, ["tiles", "idle"], art.default_art(), {})
    assert [a.slot for a in plan.assignments] == ["tiles", "idle"]


@pytest.mark.parametrize(
    ("votes", "adopted"),
    [
        ([(5, 8), (8, 5)], True),  # better on the right, then on the left
        ([(5, 8), (5, 8)], False),  # whatever is on the right wins: the reviewer can't tell
        ([(8, 5)], False),
        ([(8, 8)], False),
        ([(None, 9)], False),
    ],
)
def test_a_change_is_adopted_only_when_it_wins_from_both_sides(
    log: EventLog, votes: list[tuple[int | None, int]], adopted: bool
) -> None:
    class Reviewer:
        def chat(self, model: str, messages: list[ChatMessage], **_: Any) -> Completion:
            a, b = votes.pop(0)
            reply = {"score_a": a, "score_b": b, "notes": []}
            return Completion(json.dumps(reply), model, 1, 1, 1)

    now = art.default_art()
    new = now.model_copy(deep=True)
    desk = art_direction.Desk(Reviewer(), log, "goal")
    assert art_direction.critique(desk, "idle", now, new)["adopt"] is adopted
    assert votes == []
