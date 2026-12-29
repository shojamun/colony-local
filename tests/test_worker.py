from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from colony.__main__ import main
from colony.api import create_app
from colony.budget import ClaudeBudget
from colony.gpu import GpuGate, YieldPolicy
from colony.jobs import JobInput, submit
from colony.logs import EventLog, read_events
from colony.manager import Manager
from colony.models import ChatMessage, Completion
from colony.pipeline import Stage, run_job, run_managed_job
from colony.schemas import Role, TaskSpec, TaskStatus
from colony.store import Store
from colony.worker import Worker
from tests.test_gpu import GAME, ScriptedProbe
from tests.test_manager import NoCalls, reply
from tests.test_pipeline import GOOD, JOB, WRONG, Scripted

QUESTION = "QUESTION: Should sq accept negative numbers?"


def events(log: EventLog) -> list[str]:
    return [e["event"] for e in read_events(log.path)[0]]


def make_worker(
    store: Store, log: EventLog, tmp_path: Path, client: object, **kw: object
) -> Worker:
    return Worker(
        store=store,
        log=log,
        manager=kw.pop("manager", Manager(store, log, NoCalls())),  # type: ignore[arg-type]
        client=client,  # type: ignore[arg-type]
        model="m",
        workspaces=tmp_path,
        **kw,  # type: ignore[arg-type]
    )


# ---- queue plumbing ---------------------------------------------------------------------


def test_job_steps_never_steal_queued_tasks(store: Store, log: EventLog, tmp_path: Path) -> None:
    """Steps used to be enqueue + claim, which could take someone else's queued task."""
    other = store.enqueue(TaskSpec(role=Role.EXECUTOR, title="someone else's", instructions="x"))
    r = run_job(JOB, client=Scripted(GOOD), model="m", store=store, log=log, workspaces=tmp_path)
    assert r.stage is Stage.DONE
    rec = store.get(other)
    assert rec is not None and rec.status is TaskStatus.QUEUED


def test_job_input_validation() -> None:
    ok = JobInput(name="sq", module="sq", spec="s", tests="t")
    assert ok.to_task().role is Role.MANAGER
    for bad in ("../evil", "Sq", "os.path", "1abc", ""):
        with pytest.raises(ValidationError):
            JobInput(name="x", module=bad, spec="s", tests="t")


# ---- the worker -------------------------------------------------------------------------


def test_a_job_can_name_the_model_it_starts_on(store: Store, log: EventLog, tmp_path: Path) -> None:
    w = make_worker(store, log, tmp_path, Scripted(GOOD, GOOD))
    art = JobInput.from_job_spec(JOB).model_copy(update={"model": "qwen3:14b"})
    first, second = submit(store, log, art), submit(store, log, JobInput.from_job_spec(JOB))
    assert w.run_once() and w.run_once()
    used = {}
    for t in (first, second):
        rec = store.get(t)
        assert rec and rec.result
        used[t] = rec.result.model
    assert used == {first: "qwen3:14b", second: "m"}  # the rest keep the worker's own
    with pytest.raises(ValidationError):
        JobInput(name="x", module="x", spec="s", tests="t", model="rm -rf /")


def test_worker_runs_a_queued_job(store: Store, log: EventLog, tmp_path: Path) -> None:
    w = make_worker(store, log, tmp_path, Scripted(GOOD))
    tid = submit(store, log, JobInput.from_job_spec(JOB))
    assert w.run_once() is True
    rec = store.get(tid)
    assert rec is not None and rec.status is TaskStatus.DONE and rec.result is not None
    summary = json.loads(rec.result.output)
    assert rec.result.ok and summary["stage"] == "done" and summary["lint_issues"] == []
    assert (Path(rec.result.artifacts[0]) / "sq.py").exists()
    steps = store._all("SELECT spec FROM tasks WHERE id != ?", (tid,))
    assert {TaskSpec.model_validate_json(s["spec"]).parent_id for s in steps} == {tid}
    assert w.run_once() is False  # queue empty
    assert "worker.claimed" in events(log) and "worker.finished" in events(log)


def test_failed_job_is_recorded_not_requeued(store: Store, log: EventLog, tmp_path: Path) -> None:
    manager = Manager(store, log, Scripted("hint"), bigger_model=None)
    w = make_worker(store, log, tmp_path, Scripted(*[WRONG] * 6), manager=manager, max_rounds=1)
    tid = submit(store, log, JobInput.from_job_spec(JOB))
    w.run_once()
    rec = store.get(tid)
    assert rec is not None and rec.status is TaskStatus.DONE  # finished, with ok=False
    assert rec.result is not None and not rec.result.ok
    assert json.loads(rec.result.output)["triages"] == ["retry_hint", "ask_user"]


def test_crash_puts_the_job_back(store: Store, log: EventLog, tmp_path: Path) -> None:
    class Boom:
        def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
            raise ConnectionError("ollama is down")

    tid = submit(store, log, JobInput.from_job_spec(JOB))
    make_worker(store, log, tmp_path, Boom()).run_once()
    rec = store.get(tid)
    assert (
        rec is not None
        and rec.status is TaskStatus.QUEUED
        and "ollama is down" in (rec.error or "")
    )
    assert "worker.error" in events(log)


def test_worker_renews_its_lease_while_working(store: Store, log: EventLog, tmp_path: Path) -> None:
    beats = threading.Event()

    class Slow(Scripted):
        def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
            assert beats.wait(5), "no heartbeat during a slow model call"
            return super().chat(model, messages)

    w = make_worker(store, log, tmp_path, Slow(GOOD), heartbeat_s=0.01)
    original = store.heartbeat

    def spy(task_id: str, worker_id: str) -> bool:
        beats.set()
        return original(task_id, worker_id)

    store.heartbeat = spy  # type: ignore[method-assign]
    submit(store, log, JobInput.from_job_spec(JOB))
    assert w.run_once()


def test_worker_waits_for_the_game(store: Store, log: EventLog, clock, tmp_path: Path) -> None:
    gate = GpuGate(
        store, log, ScriptedProbe(GAME), policy=YieldPolicy(enter_samples=1), interval_s=0.01
    )
    w = make_worker(store, log, tmp_path, NoCalls(), gate=gate)
    tid = submit(store, log, JobInput.from_job_spec(JOB))

    def tick_clock_then_stop() -> None:
        for _ in range(20):
            clock.advance(1)
            threading.Event().wait(0.01)
        w.stop.set()

    t = threading.Thread(target=tick_clock_then_stop)
    t.start()
    w.run_forever(idle_s=0.01)
    t.join()
    rec = store.get(tid)
    assert rec is not None and rec.status is TaskStatus.QUEUED  # never claimed while paused
    assert events(log)[-1] == "worker.stopped"


# ---- questions mid-job ------------------------------------------------------------------


def test_executor_question_answered_by_manager(store: Store, log: EventLog, tmp_path: Path) -> None:
    worker = Scripted(QUESTION, GOOD)
    manager = Manager(store, log, Scripted(reply("Yes; squaring works for any int.", 0.9)))
    run = run_managed_job(
        JOB, manager=manager, client=worker, model="m", store=store, log=log, workspaces=tmp_path
    )
    assert run.final.stage is Stage.DONE
    assert [r.outcome for r in run.final.rounds] == ["asked", "passed"]
    told = worker.seen[1][-1]["content"]
    assert "Answer (local): Yes; squaring works for any int." in told
    assert "worker.asked" in events(log)


def test_question_for_the_user_blocks_the_job(store: Store, log: EventLog, tmp_path: Path) -> None:
    manager = Manager(store, log, Scripted(reply("Your call.", 0.9, kind="preference")))
    run = run_managed_job(
        JOB,
        manager=manager,
        client=Scripted(QUESTION),
        model="m",
        store=store,
        log=log,
        workspaces=tmp_path,
    )
    assert run.final.stage is Stage.BLOCKED and run.triages == []
    assert run.final.question_id is not None
    (msg,) = store.inbox(None)
    assert msg.body["question"] == "Should sq accept negative numbers?"


def test_question_without_a_manager_keeps_going(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    worker = Scripted(QUESTION, GOOD)
    r = run_job(JOB, client=worker, model="m", store=store, log=log, workspaces=tmp_path)
    assert r.stage is Stage.DONE
    assert "Make the most sensible choice" in worker.seen[1][-1]["content"]


# ---- CLI and API ------------------------------------------------------------------------


def test_cli_submit_and_inbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("COLONY_HOME", str(tmp_path))
    assert main(["submit", "--toy"]) == 0
    jobs = tmp_path / "jobs.json"
    jobs.write_text(json.dumps({"name": "sq", "module": "sq", "spec": "s", "tests": "t"}))
    assert main(["submit", str(jobs)]) == 0
    assert main(["inbox"]) == 0
    out = capsys.readouterr().out
    assert out.count("queued ") == 7 and "Nothing waiting for you." in out
    store = Store(tmp_path / "colony.db")
    assert store.counts()["queued"] == 7
    store.close()


def test_api_jobs_and_inbox(store: Store, log: EventLog) -> None:
    with TestClient(create_app(store, ClaudeBudget(store), log)) as c:
        r = c.post("/jobs", json={"name": "sq", "module": "sq", "spec": "s", "tests": "t"})
        assert r.status_code == 201
        assert c.get(f"/tasks/{r.json()['id']}").json()["spec"]["role"] == "manager"
        assert (
            c.post(
                "/jobs", json={"name": "x", "module": "../x", "spec": "s", "tests": "t"}
            ).status_code
            == 422
        )
        assert c.get("/inbox").json() == []


def test_every_event_from_a_worker_names_it(store: Store, log: EventLog, tmp_path: Path) -> None:
    submit(store, log, JobInput(name="square", module="sq", spec=JOB.spec, tests=JOB.tests))
    w = make_worker(store, log, tmp_path, Scripted(GOOD))
    w.run_once()
    events, _ = read_events(log.path)
    job_events = [e for e in events if e["event"] != "job.submitted"]
    assert job_events and all(e.get("worker") == w.worker_id for e in job_events)
    assert {"model.call", "test.run", "lint.run", "worker.finished"} <= {
        e["event"] for e in job_events
    }


def test_drain_announces_itself_and_stops_when_empty(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    submit(store, log, JobInput(name="square", module="sq", spec=JOB.spec, tests=JOB.tests))
    w = make_worker(store, log, tmp_path, Scripted(GOOD))
    w.drain()
    names = [e["event"] for e in read_events(log.path)[0]]
    assert names[1] == "worker.started" and names[-1] == "worker.stopped"
    assert names.count("worker.finished") == 1
