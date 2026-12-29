"""A long-running worker: claims jobs from the queue and runs them under the manager.

One worker per GPU is the efficient setup on a 12 GB card: one model stays resident and nothing
fights over VRAM. More workers are safe (claims are atomic), they just queue on the GPU.

* While it holds a job it renews the lease from a background thread, so a slow model call
  (or a long pause for a game) never looks like a crash. If the worker really dies, the lease
  runs out and the control plane puts the job back on the queue.
* Before claiming, it checks the GPU gate, so it never takes a job it can't start.
* `stop` is checked between jobs: Ctrl+C lets the current job finish, a second Ctrl+C quits.
"""

from __future__ import annotations

import json
import os
import socket
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path

from colony.coding import CodingClient
from colony.gpu import GpuGate
from colony.jobs import job_from_task, start_model
from colony.lessons import lessons
from colony.logs import EventLog
from colony.manager import Manager
from colony.models import ModelClient
from colony.pipeline import ManagedRun, Stage, run_managed_job
from colony.progress import clear_job, hold, paused
from colony.schemas import Result, Role, TaskSpec
from colony.store import Store


def default_worker_id() -> str:
    return f"worker-{socket.gethostname()}-{os.getpid()}"


def summarize(run: ManagedRun) -> dict[str, object]:
    final = run.final
    return {
        "stage": final.stage.value,
        "model": final.model,
        "attempts": len(run.reports),
        "rounds": sum(len(r.rounds) for r in run.reports),
        "triages": [t.action for t in run.triages],
        "question_id": final.question_id,
        "workspace": final.workspace,
        "lint_issues": final.lint_issues,  # left over when done; [] means ready to adopt
        # the last few rounds, so a squad lead can say why a job failed
        "last_rounds": [
            {"outcome": r.outcome, "detail": r.detail[-400:]}
            for rep in run.reports
            for r in rep.rounds
        ][-4:],
    }


@dataclass
class Worker:
    store: Store
    log: EventLog
    manager: Manager
    client: ModelClient
    model: str
    workspaces: Path
    gate: GpuGate | None = None
    worker_id: str = field(default_factory=default_worker_id)
    heartbeat_s: float = 30.0
    max_rounds: int = 3
    stop: threading.Event = field(default_factory=threading.Event)

    def __post_init__(self) -> None:
        # Every event from this worker, the pipeline included, says which worker it was.
        self.log = self.log.bind(worker=self.worker_id)
        if isinstance(self.client, CodingClient):
            self.client = replace(self.client, log=self.log)

    def run_once(self) -> bool:
        """Claim and run one job. False when the queue had nothing for us."""
        task = self.store.claim(Role.MANAGER, self.worker_id)
        if task is None:
            return False
        self.log.emit("worker.claimed", agent="manager", task_id=task.id, worker=self.worker_id)
        done, lost = threading.Event(), threading.Event()
        beat = threading.Thread(target=self._beat, args=(task, done, lost), daemon=True)
        beat.start()
        try:
            job = replace(job_from_task(task), lessons=tuple(lessons(self.store, "executor")))
            run = run_managed_job(
                job,
                manager=self.manager,
                client=self.client,
                model=start_model(task, self.model),
                store=self.store,
                log=self.log,
                workspaces=self.workspaces,
                max_rounds=self.max_rounds,
                gate=self.gate,
                parent_id=task.id,
            )
        except Exception as exc:  # a bug or an outage, not a failed job: let it be retried
            status = self.store.fail(task.id, self.worker_id, repr(exc))
            self.log.emit(
                "worker.error",
                level="error",
                task_id=task.id,
                error=repr(exc)[:500],
                new_status=status.value if status else None,
            )
            return True
        finally:
            done.set()
            beat.join()

        summary = summarize(run)
        ok = run.final.stage is Stage.DONE
        result = Result(
            task_id=task.id,
            ok=ok,
            output=json.dumps(summary),
            artifacts=[run.final.workspace] if ok else [],
            model=run.final.model,
            tokens_out=sum(r.tokens_out for r in run.reports),
        )
        if not self.store.complete(task.id, self.worker_id, result):
            self.log.emit("worker.lost_lease", level="warn", task_id=task.id)
        clear_job(self.store, task.id)  # finished: nothing left to resume
        self.log.emit(
            "worker.finished",
            level="info" if ok else "warn",
            task_id=task.id,
            stage=summary["stage"],
            attempts=summary["attempts"],
        )
        return True

    def _beat(self, task: TaskSpec, done: threading.Event, lost: threading.Event) -> None:
        while not done.wait(self.heartbeat_s):
            if not self.store.heartbeat(task.id, self.worker_id):
                lost.set()
                return

    def drain(self) -> None:
        """Run jobs until the queue is empty (or stop is set), then stop."""
        self.log.emit("worker.started", worker=self.worker_id, model=self.model)
        try:
            while not self.stop.is_set():
                hold(self.store)  # paused: wait before taking new work
                if not self.run_once():
                    break
        finally:
            self.log.emit("worker.stopped", worker=self.worker_id)

    def run_forever(self, idle_s: float = 5.0) -> None:
        self.log.emit("worker.started", worker=self.worker_id, model=self.model)
        try:
            while not self.stop.is_set():
                if paused(self.store):
                    self.stop.wait(2.0)
                    continue
                if self.gate is not None and not self.gate.tick():
                    self.stop.wait(self.gate.interval_s)  # a game has the GPU
                    continue
                if not self.run_once():
                    self.stop.wait(idle_s)
        finally:
            self.log.emit("worker.stopped", worker=self.worker_id)
