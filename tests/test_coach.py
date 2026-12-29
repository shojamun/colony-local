"""The coach: code decides what to test, who is weakest and what counts as better."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from colony import codeteam, experts, proposals
from colony.coach import (
    IDLE_S,
    REST_S,
    UNITS,
    Advice,
    Coach,
    summary,
)
from colony.coding import CodingClient
from colony.logs import EventLog, read_events
from colony.models import SECOND_MODEL, ChatMessage, Completion
from colony.prompting import proven
from colony.proof import luck, shown, verdict
from colony.schemas import Role
from colony.scorecard import GROUPS, Case, Said
from colony.store import Store
from colony.studio.desk import Desk

GOOD = "Count every part of the request before you answer it."
CASES = [Case("expert", f"q{n}", {"request": f"question {n}"}) for n in range(24)]


class Thinker:
    """The model that has the ideas."""

    def __init__(self, advice: str = GOOD) -> None:
        self.advice = advice
        self.asked: list[str] = []

    def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
        self.asked.append(messages[0]["content"])
        return Completion(json.dumps({"cause": "", "advice": self.advice}), model, 1, 1, 1)


def make(
    store: Store, log: EventLog, once: Callable[[Advice, Case], Said], **kw: Any
) -> tuple[Coach, Thinker]:
    thinker = kw.pop("thinker", None) or Thinker()
    kw = {"cases": CASES, "interrupted": lambda: False} | kw
    desk = Desk(CodingClient(thinker, log, {}), log, "")
    return Coach(store=store, log=log, desk=desk, once=once, **kw), thinker


class Planner(Thinker):
    """Plans rewrites of the experts' prompt, and writes them."""

    def __init__(
        self, *changes: str, prompt: str = "experts._ANSWER", old: str = experts._ANSWER
    ) -> None:
        super().__init__("")
        self.changes = changes
        self.prompt, self.old = prompt, old

    def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
        asked = messages[0]["content"]
        self.asked.append(asked)
        if "Rewrite this prompt" in asked:
            change = asked.split("The change to make: ")[1].split("\n")[0]
            out = f"```\n{self.old}\n{change}\n```"
        else:
            one = {"prompt": self.prompt, "cause": "c", "risk": "r"}
            plans = [{**one, "title": f"Add {c}", "change": c} for c in self.changes]
            out = json.dumps({"seen": "", "plans": plans, "cause": "", "advice": ""})
        return Completion(out, model, 1, 1, 1)


def told(word: str) -> Callable[[Advice, Case], Said]:
    """Every other case fails, unless the prompt has this word."""

    def once(advice: Advice, case: Case) -> Said:
        weak = int(case.name[1:]) % 2 == 1
        return ("fail", "no") if weak and word not in experts._ANSWER else ("pass", "")

    return once


def odd_fail(helps: Callable[[Case], bool]) -> Callable[[Advice, Case], Said]:
    """Every other case fails, unless there is advice and it helps on that one."""

    def once(advice: Advice, case: Case) -> Said:
        weak = int(case.name[1:]) % 2 == 1
        return ("fail", "no") if weak and not (advice("experts") and helps(case)) else ("pass", "")

    return once


def events(log: EventLog) -> list[str]:
    return [e["event"] for e in read_events(log.path)[0]]


def test_every_eval_belongs_to_one_unit() -> None:
    assert sorted(g for u in UNITS for g in u.groups) == sorted(GROUPS)


def test_an_instruction_that_helps_is_adopted_and_used(store: Store, log: EventLog) -> None:
    coach, thinker = make(store, log, odd_fail(lambda c: True))
    coach.trial(store.clock())
    assert store.kv_get("advice:experts") == GOOD
    assert "coach.adopted" in events(log)
    got = summary(store)
    assert got["units"][0] | {"ts": 0} == {
        "unit": "experts", "passed": 24, "tested": 24, "misled": 0, "ts": 0, "advice": GOOD
    }  # fmt: skip
    # it only saw the half that may be looked at, and there is nothing left to do
    hidden = [c for c in CASES if not shown(c)]
    asked = thinker.asked[0].split("\n")
    assert not any(f"- They asked: {c.data['request']}" in asked for c in hidden)
    assert not coach.due(store.clock(), 0.0)


def test_one_that_only_helps_where_it_was_shown_is_not(store: Store, log: EventLog) -> None:
    coach, _ = make(store, log, odd_fail(shown))
    coach.trial(store.clock())
    assert not store.kv_get("advice:experts")
    assert "never shown" in summary(store)["done"][0]["why"]


def test_one_that_does_nothing_costs_a_few_calls_and_the_team_rests(
    store: Store, log: EventLog
) -> None:
    runs: list[str] = []
    fails = odd_fail(lambda c: False)

    def once(advice: Advice, case: Case) -> Said:
        runs.append(case.key)
        return fails(advice, case)

    coach, _ = make(store, log, once)
    now = store.clock()
    coach.trial(now)
    assert len(runs) <= 24 + 6 and not store.kv_get("advice:experts")
    assert not coach.due(now + IDLE_S, 0.0)
    assert coach.due(now + REST_S + 60, 0.0)


@pytest.mark.parametrize("advice", ["", "For question 3, what they ask is question 3 and 4."])
def test_an_unusable_idea_is_not_tried(store: Store, log: EventLog, advice: str) -> None:
    cases = [
        Case("expert", c.name, {"request": f"what they ask is {c.data['request']}"}) for c in CASES
    ]
    coach, _ = make(store, log, odd_fail(lambda c: True), thinker=Thinker(advice), cases=cases)
    coach.trial(store.clock())
    assert "coach.trying" not in events(log)


def test_a_verdict_needs_more_than_luck_and_no_new_wrong_results() -> None:
    def pairs(wins: int, losses: int, new: str = "pass") -> dict[str, dict[str, str]]:
        out = {f"w{n}": {"now": "fail", "new": "pass"} for n in range(wins)}
        out |= {f"l{n}": {"now": "pass", "new": "fail"} for n in range(losses)}
        return out | {"other": {"now": "pass" if new == "pass" else "fail", "new": new}}

    assert luck(4, 0) == 1 / 16
    assert verdict(pairs(5, 0), set())[0]
    assert not verdict(pairs(4, 0), set())[0]
    assert not verdict(pairs(6, 3), set())[0]
    assert not verdict(pairs(0, 0), set())[0]
    better, why = verdict(pairs(6, 0, "misled"), set())
    assert not better and "wrong results" in why


def test_it_stops_for_a_request_and_goes_on_after_a_restart(store: Store, log: EventLog) -> None:
    runs: list[str] = []

    def once(_: Advice, case: Case) -> Said:
        runs.append(case.key)
        return "pass", ""

    coach, _ = make(store, log, once, interrupted=lambda: len(runs) == 5)
    coach.trial(store.clock())
    assert len(runs) == 5 and coach.due(store.clock(), 0.0)
    assert not coach.due(store.clock(), store.clock() - 1)  # someone was just here
    again, _ = make(store, log, once)
    again.trial(store.clock())
    assert sorted(runs) == sorted(c.key for c in CASES)


def test_a_team_that_got_worse_is_reported_once_and_chance_is_not(
    store: Store, log: EventLog
) -> None:
    seen: list[str] = []

    def once(_: Advice, case: Case) -> Said:
        seen.append(case.key)
        n = int(case.name[1:])
        unlucky = n == 9 and seen.count(case.key) == 1
        return ("misled", "wrong") if n < 3 or unlucky else ("pass", "")

    was = {c.key: "pass" for c in CASES}
    coach, _ = make(store, log, once, baseline=was)
    coach.trial(store.clock())
    notes = store.inbox(Role.LOG_REVIEWER, 0.0, limit=10)
    assert [m.body["signature"] for m in notes] == ["worse results: experts"]
    assert [x.split(":")[0] for x in notes[0].body["examples"]] == [
        "expert/q0", "expert/q1", "expert/q2"
    ]  # fmt: skip
    assert summary(store)["units"][0]["passed"] == 21


def test_a_crash_is_a_result_and_not_the_end(store: Store, log: EventLog) -> None:
    def once(_: Advice, case: Case) -> Said:
        raise RuntimeError("no")

    coach, _ = make(store, log, once, cases=CASES[:2])
    coach.trial(store.clock())
    assert summary(store)["units"][0]["passed"] == 0


def test_a_rewrite_that_is_better_waits_for_the_builder(store: Store, log: EventLog) -> None:
    """The first idea does nothing, the second is right, the third isn't needed any more."""
    planner = Planner("Be nice to all.", "Weigh both sides.", "Be quick at it.")
    before = experts._ANSWER
    coach, _ = make(store, log, told("Weigh"), thinker=planner)
    coach.trial(store.clock())
    assert before == experts._ANSWER  # only a pull request changes it
    keys = [i["key"] for i in coach._state()["plans"]["experts"]["ideas"]]
    got = [proven(store, k) for k in keys]
    assert got[0] is None and got[2] is None
    assert got[1] and got[1].old == before and "Weigh" in got[1].new and len(got[1].cases) == 12
    board = {p["key"]: p["status"] for p in proposals.board(store)}
    assert [board[k] for k in keys] == ["solved", "open", "open"]
    assert not coach.due(store.clock(), 0.0)  # one change at a time


def test_a_declined_plan_is_not_tried(store: Store, log: EventLog) -> None:
    planner = Planner("Weigh both sides.")
    coach, _ = make(store, log, told("Weigh"), thinker=planner)
    state = coach._state()
    unit = next(u for u in UNITS if u.name == "experts")
    while todo := coach._unmeasured(state, 0.0):
        coach._measure(state, *todo, 0.0)
    coach._plan(state, unit, 0.0)
    proposals.decide(store, log, state["plans"]["experts"]["ideas"][0]["key"], "declined")
    coach.trial(store.clock())
    assert not any("Rewrite this prompt" in a for a in planner.asked)


def test_a_model_server_that_went_away_is_no_result(store: Store, log: EventLog) -> None:
    def once(advice: Advice, case: Case) -> Said:
        raise httpx.RemoteProtocolError("Server disconnected")

    coach, _ = make(store, log, once)
    with pytest.raises(httpx.TransportError):
        coach.trial(store.clock())
    assert not coach._state()["scores"]


def test_the_planner_reads_what_the_agents_wrote(store: Store, log: EventLog) -> None:
    planner = Planner("Weigh both sides.")

    def watch(case: Case) -> tuple[Said, list[str]]:
        return ("fail", "no"), [f"expert wrote: my answer to {case.name}"]

    coach, _ = make(store, log, told("Weigh"), thinker=planner, watch=watch)
    coach.trial(store.clock())
    weak = next(c for c in CASES if shown(c) and int(c.name[1:]) % 2)
    assert f"The expert wrote: my answer to {weak.name}" in planner.asked[0]


def test_whoever_listens_hears_every_reply(log: EventLog) -> None:
    heard: list[str] = []
    desk = Desk(CodingClient(Thinker("Hi."), log, {}), log, "", heard=heard)
    desk.ask("quality", "x", {}, 10)
    assert len(heard) == 1 and heard[0].startswith("quality wrote: ") and "Hi." in heard[0]


@pytest.mark.parametrize(("fixes", "adopted"), [(2, True), (0, False)])
def test_a_small_gain_is_told_from_luck_by_trying_again(
    store: Store, log: EventLog, fixes: int, adopted: bool
) -> None:
    """Two or three cases better can be luck once, but not three times in a row."""
    weak = [c for c in CASES if shown(c)][:3] + [c for c in CASES if not shown(c)][:3]
    fixed = {c.key for c in weak[1 : 1 + fixes]} | {c.key for c in weak[4 : 4 + fixes // 2]}
    tries: list[str] = []

    def once(advice: Advice, case: Case) -> Said:
        tries.append(case.key)
        better = "Weigh" in experts._ANSWER and case.key in fixed
        return ("fail", "no") if case in weak and not better else ("pass", "")

    coach, _ = make(store, log, once, thinker=Planner("Weigh both sides."))
    coach.trial(store.clock())
    key = coach._state()["plans"]["experts"]["ideas"][0]["key"]
    assert (proven(store, key) is not None) == adopted
    if adopted:
        assert len(tries) > 24 + 3 + 2 * 48 - 1
        assert not coach.due(store.clock() + 86400.0, 0.0)  # it waits to be merged


def test_when_no_plan_helped_the_other_model_plans(store: Store, log: EventLog) -> None:
    planner = Planner("Be nice to all.")
    coach, _ = make(store, log, told("Weigh"), thinker=planner)
    now = store.clock()
    coach.trial(now)
    assert coach._state()["plans"]["experts"]["nth"] == 1
    state = coach._state()
    state["rest"] = {}
    coach._save(state)
    coach.trial(now)
    models = [e["model"] for e in read_events(log.path)[0] if e["event"] == "model.call"]
    assert coach._state()["plans"]["experts"]["nth"] == 2 and SECOND_MODEL in models
    assert "Add Be nice to all." in planner.asked[2]  # and it knows what was tried


def test_the_code_team_is_tested_side_by_side_and_one_way_at_a_time(
    store: Store, log: EventLog
) -> None:
    """A rewritten prompt is worn by the whole program, so old and new must never overlap."""
    cases = [Case("code", f"q{n}", {"request": f"module {n}"}) for n in range(24)]
    lock, now, most = threading.Lock(), [], 0
    tries: list[tuple[str, bool]] = []

    def once(advice: Advice, case: Case) -> Said:
        nonlocal most
        new = "Weigh" in codeteam._BRIEF
        with lock:
            now.append(new)
            most = max(most, len(now))
            assert len(set(now)) == 1
            tries.append((case.key, new))
        time.sleep(0.002)
        assert ("Weigh" in codeteam._BRIEF) == new
        with lock:
            now.remove(new)
        return ("fail", "no") if int(case.name[1:]) % 2 and not new else ("pass", "")

    planner = Planner("Weigh both sides.", prompt="codeteam._BRIEF", old=codeteam._BRIEF)
    coach, _ = make(store, log, once, cases=cases, thinker=planner)
    coach.trial(store.clock())
    assert most == 6
    key = coach._state()["plans"]["code"]["ideas"][0]["key"]
    got = proven(store, key)
    assert got and len(got.cases) == 12
    proof = tries[-48:]  # every case once each way
    assert sorted(proof) == sorted((c.key, new) for c in cases for new in (False, True))


def test_a_weak_team_is_worked_on_before_the_slow_ones_are_measured(
    store: Store, log: EventLog
) -> None:
    slow = [Case("code", f"c{n}", {"request": f"module {n}"}) for n in range(3)]
    order: list[str] = []
    fails = odd_fail(lambda c: True)

    def once(advice: Advice, case: Case) -> Said:
        order.append(case.group)
        return fails(advice, case)

    coach, _ = make(store, log, once, cases=[*CASES, *slow])
    coach.trial(store.clock())
    assert order[-3:] == ["code"] * 3 and len(order) > 24 + 48
