"""The improvement loop: when Colony has nothing else to do, management picks the art with
the most room to get better and plans a round for it."""

from __future__ import annotations

from pathlib import Path

import pytest

from colony import improve, progress
from colony.jobs import JobInput, submit
from colony.logs import EventLog, read_events
from colony.schemas import Result
from colony.store import Store

SLOTS = ["palette", "tiles", "props", "decor", "idle"]


class FakeGate:
    def __init__(self) -> None:
        self.clear = True

    def tick(self) -> bool:
        return self.clear


class Runs:
    """Stands in for the Director: records what it was asked to run, adopts what it's told."""

    def __init__(self, adopt: set[str] | None = None) -> None:
        self.calls: list[tuple[list[str] | None, bool]] = []
        self.adopt = adopt or set()

    def __call__(self, slots: list[str] | None, resume: bool) -> dict[str, list[int]]:
        self.calls.append((slots, resume))
        return {s: ([1] if s in self.adopt else []) for s in (slots or ["palette"])}


def make(store: Store, log: EventLog, tmp_path: Path, runs: Runs, **kw: object) -> improve.Improver:
    kw.setdefault("slots", SLOTS)
    return improve.Improver(store=store, log=log, home=tmp_path, gate=FakeGate(), start=runs, **kw)  # type: ignore[arg-type]


def test_it_waits_while_anything_else_is_going_on(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    runs = Runs()
    imp = make(store, log, tmp_path, runs)
    progress.pause(store, log)
    assert imp.step() == "paused"
    progress.resume(store, log)
    imp.gate.clear = False  # type: ignore[attr-defined]
    assert imp.step() == "the GPU is busy"
    imp.gate.clear = True  # type: ignore[attr-defined]
    tid = submit(
        store, log, JobInput(name="x", module="x", spec="do x", tests="def test_x():\n    pass\n")
    )
    assert imp.step() == "1 job on the queue"
    store.end(tid, Result(task_id=tid, ok=True))
    store.kv_set(improve.ALIVE_KEY, str(store.clock()))  # someone is running `colony direct`
    assert imp.step() == "a plan is running"
    assert runs.calls == [] and tid


def test_when_idle_it_plans_the_slots_that_went_longest_without_a_change(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    runs = Runs(adopt={"palette"})
    imp = make(store, log, tmp_path, runs, per_run=2, cooldown_s=0)
    assert imp.step() == "improving palette, tiles"
    # palette just got better; the two never touched come first next time
    assert imp.step() == "improving props, decor"
    assert imp.step() == "improving idle, tiles"
    kinds = [e["event"] for e in read_events(log.path)[0]]
    assert kinds.count("improve.started") == 3 and kinds.count("improve.finished") == 3


def test_a_slot_that_keeps_missing_backs_off(store: Store, log: EventLog, tmp_path: Path) -> None:
    runs = Runs()
    imp = make(store, log, tmp_path, runs, slots=["tiles"], per_run=1, cooldown_s=0)
    for _ in range(improve.MISSES_BEFORE_BACKOFF):
        assert imp.step() == "improving tiles"
    assert imp.step() == improve.RESTING
    store.clock = lambda: 1e12  # long after: worth another try
    assert imp.step() == "improving tiles"


def test_it_rests_between_runs_and_finishes_a_stopped_plan_first(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    runs = Runs()
    (tmp_path / "plans").mkdir()
    (tmp_path / "plans" / "current.json").write_text(
        '{"round": 2, "rounds": 2, "slots": ["decor"]}', encoding="utf-8"
    )
    imp = make(store, log, tmp_path, runs, cooldown_s=600)
    assert imp.step() == "finishing the stopped plan"
    assert runs.calls == [(None, True)]
    (tmp_path / "plans" / "current.json").unlink()
    assert imp.step() == "resting after the last run"
    assert len(runs.calls) == 1


def test_waiting_is_logged_once_per_reason(store: Store, log: EventLog, tmp_path: Path) -> None:
    imp = make(store, log, tmp_path, Runs())
    progress.pause(store, log)
    for _ in range(3):
        imp.step()
    waits = [e for e in read_events(log.path)[0] if e["event"] == "improve.waiting"]
    assert [w["reason"] for w in waits] == ["paused"]


def test_on_first_start_art_adopted_before_counts_as_improved(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    (tmp_path / "art").mkdir()
    (tmp_path / "art" / "palette.json").write_text("{}", encoding="utf-8")
    imp = make(store, log, tmp_path, Runs(), per_run=1, cooldown_s=0)
    assert imp.step() == "improving tiles"  # palette was adopted earlier; tiles never


def test_it_waits_and_says_so_while_the_model_server_is_down(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    up = [False]
    runs = Runs()
    imp = make(store, log, tmp_path, runs, models_up=lambda: up[0], cooldown_s=0)
    assert imp.step() == imp.step() == "Ollama isn't running: start it to continue"
    assert runs.calls == []
    waits = [e for e in read_events(log.path)[0] if e["event"] == "improve.waiting"]
    assert [w["level"] for w in waits] == ["warn"]
    up[0] = True
    assert imp.step().startswith("improving")


class BrokenOptimizer:
    label = "experimenting"

    def due(self, now: float, idle_since: float) -> bool:
        return True

    def trial(self, now: float) -> str:
        raise RuntimeError("no")


def test_a_failing_experiment_does_not_keep_the_art_from_improving(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    runs = Runs()
    imp = make(store, log, tmp_path, runs, cooldown_s=0, side_jobs=[BrokenOptimizer()])
    with pytest.raises(RuntimeError):
        imp.step()
    assert imp.step().startswith("improving")
    now = store.clock()
    store.clock = lambda: now + improve.RETRY_S + 1
    with pytest.raises(RuntimeError):  # later it gets another try
        imp.step()


def test_a_stopped_plan_is_not_blocked_by_its_own_leftover_job(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    runs = Runs()
    (tmp_path / "plans").mkdir()
    (tmp_path / "plans" / "current.json").write_text("{}", encoding="utf-8")
    submit(
        store, log, JobInput(name="x", module="x", spec="do x", tests="def test_x():\n    pass\n")
    )
    imp = make(store, log, tmp_path, runs)
    store.kv_set(improve.ALIVE_KEY, str(store.clock()))
    assert imp.step() == "a plan is running"  # its director is still at work
    store.kv_set(improve.ALIVE_KEY, "0")
    assert imp.step() == "finishing the stopped plan"
    assert runs.calls == [(None, True)]
