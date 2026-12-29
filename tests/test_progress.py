"""Pause and saved progress: agents wait at safe points, stopped work carries on."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from colony import progress
from colony.api import create_app
from colony.budget import ClaudeBudget
from colony.dashboard import scene as dash
from colony.jobs import JobInput, submit
from colony.logs import EventLog, read_events
from colony.pipeline import run_job
from colony.store import Store
from tests.test_pipeline import GOOD, JOB, WRONG, Scripted
from tests.test_worker import make_worker


def test_pause_and_resume_are_flags_with_events(store: Store, log: EventLog) -> None:
    assert progress.paused(store) is None
    assert progress.pause(store, log, "lunch")
    assert not progress.pause(store, log)  # already paused
    assert progress.paused(store)["reason"] == "lunch"  # type: ignore[index]
    assert progress.resume(store, log)
    assert not progress.resume(store, log)
    kinds = [e["event"] for e in read_events(log.path)[0]]
    assert kinds == ["colony.paused", "colony.resumed"]


def test_hold_waits_until_resumed(store: Store, log: EventLog) -> None:
    progress.pause(store, log)
    naps: list[float] = []

    def nap(s: float) -> None:
        naps.append(s)
        if len(naps) == 3:
            progress.resume(store, log)

    progress.hold(store, sleep=nap)
    assert len(naps) == 3


def test_a_job_saves_its_progress_every_round(store: Store, log: EventLog, tmp_path: Path) -> None:
    saved: list[dict] = []  # type: ignore[type-arg]
    run_job(
        JOB,
        client=Scripted(WRONG, GOOD),
        model="m",
        store=store,
        log=log,
        workspaces=tmp_path,
        checkpoint=saved.append,
    )
    assert [s["round"] for s in saved] == [1, 2]
    assert saved[0]["feedback"] is None and "failed" in saved[1]["feedback"]


def test_a_stopped_job_carries_on_from_its_checkpoint(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    client = Scripted(GOOD)
    resume = {
        "round": 2,
        "feedback": "Your last version failed:\nREMEMBER THIS",
        "best": None,
        "budget": 2048,
    }
    r = run_job(
        JOB, client=client, model="m", store=store, log=log, workspaces=tmp_path, resume=resume
    )
    assert r.stage.value == "done" and [x.n for x in r.rounds] == [2]
    assert "REMEMBER THIS" in client.seen[0][-1]["content"]
    assert "job.resumed" in [e["event"] for e in read_events(log.path)[0]]


def test_worker_resumes_a_saved_job_and_clears_it_when_done(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    task_id = submit(
        store, log, JobInput(name=JOB.name, module=JOB.module, spec=JOB.spec, tests=JOB.tests)
    )
    progress.save_job(
        store,
        task_id,
        {
            "attempt": 0,
            "model": "m",
            "feedback": None,
            "job": {"round": 3, "feedback": "SAVED FEEDBACK"},
        },
    )
    client = Scripted(GOOD)
    assert make_worker(store, log, tmp_path, client).run_once()
    assert "SAVED FEEDBACK" in client.seen[0][-1]["content"]
    assert progress.load_job(store, task_id) is None  # finished: nothing to resume


def test_paused_worker_takes_no_new_work(store: Store, log: EventLog, tmp_path: Path) -> None:
    submit(store, log, JobInput(name=JOB.name, module=JOB.module, spec=JOB.spec, tests=JOB.tests))
    w = make_worker(store, log, tmp_path, Scripted(GOOD))
    progress.pause(store, log)
    w.stop.set()  # the loop checks stop, so it ends while paused
    w.run_forever(idle_s=0)
    assert store.counts().get("queued") == 1


def test_dashboard_pauses_and_shows_why(tmp_path: Path) -> None:
    store = Store(tmp_path / "c.db")
    log = EventLog(tmp_path / "logs" / "e.jsonl")
    with TestClient(create_app(store, ClaudeBudget(store), log)) as c:
        assert c.post("/pause").json()["paused"]["by"] == "dashboard"
        assert c.get("/health").json()["paused"]
        s = dash.scene(read_events(log.path)[0], now=store.clock())
        assert s["paused"] and s["pause_reason"] == "you paused Colony"
        assert c.post("/resume").json()["paused"] is None
    s = dash.scene(read_events(log.path)[0], now=store.clock())
    assert not s["paused"]


def test_awake_keeps_the_pc_up_only_while_the_run_works() -> None:
    from colony.progress import awake

    calls: list[int] = []
    with pytest.raises(RuntimeError), awake(calls.append):
        assert calls == [0x80000001]
        raise RuntimeError("the run crashed")
    assert calls == [0x80000001, 0x80000000]  # released even after a crash


def test_a_run_inside_the_loop_does_not_let_the_pc_sleep_when_it_ends() -> None:
    from colony.progress import awake

    calls: list[int] = []
    with awake(calls.append):
        with awake(calls.append):
            pass
        assert calls == [0x80000001]  # the loop still holds the PC awake
    assert calls == [0x80000001, 0x80000000]


def test_a_timed_pause_ends_on_its_own(store: Store, log: EventLog, clock) -> None:
    assert progress.pause(store, log, "dinner", for_s=3600)
    clock.advance(3599)
    assert progress.paused(store)  # still paused, and nothing to clear yet
    assert not progress.expire(store, log)
    clock.advance(1)
    assert progress.paused(store) is None  # agents carry on even before anyone clears it
    assert progress.expire(store, log)  # the control plane clears it and says so
    assert not progress.expire(store, log)
    assert progress.pause(store, log)  # a fresh pause works after
    last = read_events(log.path)[0][-2]
    assert (last["event"], last["by"], last["paused_s"]) == ("colony.resumed", "timer", 3600)


def test_an_open_ended_pause_never_expires(store: Store, log: EventLog, clock) -> None:
    progress.pause(store, log)
    clock.advance(30 * 86400)
    assert progress.paused(store) and not progress.expire(store, log)


@pytest.mark.parametrize(
    ("text", "seconds"), [("90s", 90), ("45m", 2700), ("2h", 7200), ("1d", 86400), ("30", 1800)]
)
def test_pause_lengths_read_like_people_write_them(text: str, seconds: float) -> None:
    assert progress.parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "h", "-1h", "0", "soon"])
def test_bad_pause_lengths_are_refused(text: str) -> None:
    with pytest.raises(ValueError):
        progress.parse_duration(text)


def test_dashboard_pause_can_end_on_its_own(tmp_path: Path) -> None:
    store = Store(tmp_path / "c.db")
    log = EventLog(tmp_path / "logs" / "e.jsonl")
    with TestClient(create_app(store, ClaudeBudget(store), log)) as c:
        info = c.post("/pause?minutes=60").json()["paused"]
        assert info["until"] - info["since"] == 3600
        c.post("/resume")
        assert "until" not in c.post("/pause").json()["paused"]  # no minutes: until resumed
