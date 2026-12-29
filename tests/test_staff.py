"""The always-on agents: squad leads, efficiency, the resolver, lessons, failure names."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from colony.agents import JobSpec, executor_messages
from colony.efficiency import Efficiency, alerts, latest, snapshot
from colony.failures import classify
from colony.health import Staff
from colony.lessons import MAX_LESSONS, add_lesson, lessons
from colony.logs import EventLog, read_events
from colony.resolver import REPEAT, Resolver
from colony.reviewer import LogReviewer
from colony.schemas import Role
from colony.squad import SquadLeads, squad_status
from colony.store import Store


def test_classify_names_failures_stably() -> None:
    assert classify("reply hit the token limit")[0] == "token_limit"
    assert classify("import not allowed: numpy")[0] == "forbidden_import:numpy"
    a = classify("art contract: Value error, decor at (3, 4) is outside every room [x]")[0]
    b = classify("art contract: Value error, decor at (9, 1) is outside every room [x]")[0]
    assert a == b and a.startswith("contract:")
    assert classify("dunder attribute not allowed: .__dict__")[0] == "forbidden:__dict__"
    # the description is the contract's whole rule, as run 6's workers saw it
    too_many = (
        "AssertionError: 1 validation error for Art | decor.placements |   List should have "
        "at most 60 items after validation, not 337 [type=too_long, input_value=[{'prop': 'b'}]"
    )
    assert classify(too_many) == (
        "contract:decor.placements",
        "decor.placements: List should have at most 60 items",
    )
    digits = (
        "4 validation errors for Art | tiles.floors.management |   Value error, sprite uses "
        "['3', '4']; allowed: . and 0-2 [type=value_error, input_value={'ramp': []}]"
    )
    assert classify(digits)[1] == "sprite uses ['3', '4']; allowed: . and 0-2"
    assert classify("the tests fail on your reference:\nboom")[0] == "tests_vs_reference"
    assert classify("FAILED test_x.py::test_roman - assert 1 == 2")[0] == "test:test_roman"


def test_lessons_dedupe_cap_and_reach_the_executor(store: Store) -> None:
    assert add_lesson(store, "executor", "sig", "Do X.")
    assert not add_lesson(store, "executor", "sig", "Do X better.")
    assert lessons(store, "executor") == ["Do X better."]
    for i in range(MAX_LESSONS + 3):
        add_lesson(store, "executor", f"s{i}", f"rule {i}")
    assert len(lessons(store, "executor")) == MAX_LESSONS
    job = JobSpec("j", "m", "spec", "tests", lessons=("Never import numpy.",))
    assert "Never import numpy." in executor_messages(job, None)[0]["content"]
    assert "Lessons" not in executor_messages(JobSpec("j", "m", "s", "t"), None)[0]["content"]


def _squad_events(log: EventLog, worker: str, clock: Any) -> None:
    log.emit("worker.claimed", agent="manager", worker=worker)
    log.emit("job.started", job="roman", worker=worker)
    for _ in range(2):
        log.emit("test.run", failed=2, errors=0, worker=worker)
    log.emit("sandbox.rejected", detail="import not allowed: numpy", worker=worker)


def test_squad_lead_reports_struggle_to_management(log: EventLog, store: Store, clock) -> None:
    _squad_events(log, "w1", clock)
    leads = SquadLeads(store, log)
    [st] = leads.tick(clock())
    assert st.status == "struggling" and st.job == "roman" and st.round == 3
    assert "numpy" in (st.last_problem or "")
    notes = store.inbox(Role.MANAGER)
    assert notes and notes[0].body["status"] == "struggling"
    leads.tick(clock())  # nothing changed: no repeat
    assert len(store.inbox(Role.MANAGER)) == 1
    clock.advance(600)
    assert squad_status(1, "w1", [], clock()).status == "idle"


def test_efficiency_flags_a_bad_rate_while_it_happens(log: EventLog, store: Store, clock) -> None:
    for _ in range(6):
        log.emit("plan.proposed")
        log.emit("plan.rejected", reason="the tests fail on your reference: x")
    log.emit("plan.proposed")
    log.emit("plan.accepted")
    eff = Efficiency(store, log)
    snap = eff.tick(clock())
    assert snap["rates"]["gate_rejections"] == round(6 / 7, 2)
    assert [a["rule"] for a in snap["alerts"]] == ["gate_rejections"]
    assert "the tests disagree with the reference" in snap["alerts"][0]["text"]
    assert latest(store) is not None
    assert store.inbox(Role.MANAGER) and store.inbox(Role.LOG_REVIEWER)
    eff.tick(clock())  # alerts don't repeat within the re-alert window
    clock.advance(1000)
    Efficiency(store, log).tick(clock())  # nor later or after a restart, with nothing new
    assert len(store.inbox(Role.MANAGER)) == 1
    log.emit("plan.proposed")
    log.emit("plan.rejected", reason="the tests fail on your reference: x")
    eff.tick(clock())
    assert len(store.inbox(Role.MANAGER)) == 2


def test_unchanged_numbers_are_not_logged_again(store: Store, log: EventLog, clock) -> None:
    eff = Efficiency(store, log)
    for _ in range(5):
        eff.tick(clock())
        clock.advance(60)
    kinds = [e["event"] for e in read_events(log.path)[0]]
    assert kinds.count("efficiency.snapshot") == 1
    assert latest(store)["ts"] == clock() - 60  # type: ignore[index]  # the dashboard's is fresh


def test_efficiency_does_not_judge_tiny_samples() -> None:
    events = [{"event": "worker.finished", "stage": "failed", "ts": 0.0}]
    assert alerts(snapshot(events, 1.0)) == []


def test_resolver_applies_the_playbook_once(log: EventLog, store: Store, clock) -> None:
    for _ in range(REPEAT):
        log.emit("sandbox.rejected", detail="import not allowed: numpy")
    r = Resolver(store, log, LogReviewer(log, store))
    r.tick(clock())
    assert any("numpy" in t for t in lessons(store, "executor"))
    assert r.resolved[0]["signature"] == "forbidden_import:numpy"
    r.tick(clock())
    assert len(r.resolved) == 1  # resolved recently: not again


def test_failures_without_a_name_are_not_taken_for_one_failure(
    log: EventLog, store: Store, clock
) -> None:
    for why in ("the lamp is too dark", "the lamp is too dark", "no door", "a wall is missing"):
        log.emit("plan.rejected", reason=why)
    Resolver(store, log, LogReviewer(log, store)).tick(clock())
    assert not store.inbox(Role.LOG_REVIEWER)
    for _ in range(REPEAT):
        log.emit("plan.rejected", reason="no door")
    Resolver(store, log, LogReviewer(log, store)).tick(clock())
    assert [m.body["signature"] for m in store.inbox(Role.LOG_REVIEWER)] == ["other:no_door"]


def test_rejected_drafts_are_escalated_not_taught(log: EventLog, store: Store, clock) -> None:
    """The worker was told the rule already, so the instructions are at fault, not the worker.
    Lessons a model made up from such failures were wrong, and stayed in every prompt."""
    for _ in range(REPEAT):
        log.emit("plan.rejected", reason="it breaks the art contract: tile wall is flat")
    r = Resolver(store, log, LogReviewer(log, store))
    r.tick(clock())
    r.tick(clock())
    assert not lessons(store, "executor")
    [note] = store.inbox(Role.LOG_REVIEWER)
    assert note.body["needs_system_change"]


def test_staff_keeps_cadence_and_survives_a_crash(log: EventLog, clock) -> None:
    seen: list[str] = []

    class Agent:
        def __init__(self, name: str, boom: bool = False) -> None:
            self.name, self.boom = name, boom

        def tick(self, now: float) -> None:
            seen.append(self.name)
            if self.boom:
                raise RuntimeError("bug")

    staff = Staff(log, [("a", Agent("a", boom=True), 0.0), ("b", Agent("b"), 60.0)])
    staff.tick(0.0)
    staff.tick(30.0)
    staff.tick(61.0)
    assert seen == ["a", "b", "a", "a", "b"]
    errors = [json.loads(x) for x in log.path.read_text().splitlines()]
    assert sum(e["event"] == "staff.error" for e in errors) == 3


def test_squad_goes_off_duty_when_its_worker_stops(log: EventLog, store: Store, clock) -> None:
    from colony.health import staff_state
    from colony.logs import read_events

    _squad_events(log, "w1", clock)
    leads = SquadLeads(store, log)
    leads.tick(clock())
    log.emit("worker.stopped", worker="w1")
    clock.advance(4000)  # long gone: no longer on the floor
    leads.tick(clock())
    events, _ = read_events(log.path)
    assert events[-1]["event"] == "squad.update" and events[-1]["status"] == "off duty"
    assert staff_state(store, events, clock())["squads"] == []


def test_a_leads_own_updates_do_not_keep_a_stopped_worker_on_duty(
    store: Store, log: EventLog, clock
) -> None:
    from colony.dashboard.scene import tail_events
    from colony.squad import teams

    # its "worker.stopped" is no longer in the part of the log that gets read
    log.emit("squad.update", worker="w-gone", team=1, status="idle", text="Squad 1: idle")
    assert teams(tail_events(log.path), clock()) == {}
    SquadLeads(store, log).tick(clock())
    assert len(tail_events(log.path)) == 1  # and nobody speaks for it again


def test_efficiency_sees_models_being_swapped_in_and_out(log: EventLog, clock) -> None:
    for n in range(12):
        log.emit(
            "model.call", latency_ms=2000 + 40_000 * (n % 6 == 0), load_ms=40_000 * (n % 6 == 0)
        )
    snap = snapshot(read_events(log.path)[0], clock())
    assert [a["rule"] for a in alerts(snap)] == ["model_loading"]


def test_efficiency_counts_the_time_of_colony_s_own_tests(
    log: EventLog, store: Store, clock, tmp_path: Path
) -> None:
    """They were most of all calls, in a log nobody read: "model loading 0%", after three hours
    that were two thirds loading."""
    trials = EventLog(tmp_path / "trials.jsonl", clock)
    for _ in range(12):
        trials.emit("model.call", agent="executor", latency_ms=50_000, load_ms=30_000)
        trials.emit("test.run", failed=3)
    snap = Efficiency(store, log, trials=trials.path).tick(clock())
    assert [a["rule"] for a in snap["alerts"]] == ["model_loading"]
    assert snap["rates"]["test_failures"] is None  # a trial may fail
