"""Job pipeline: BUILD -> PROVE, looping back with test feedback, until DONE or FAILED.

The stage order is enforced here, not left to the agents: code reaches PROVE only after the
sandbox accepts it, and a job is DONE only when its acceptance tests pass. Every stage runs as a
queued task in the store, so it shows up in health, logs and the reviewer like any other work.

Phase 2 runs the workers inline (enqueue, then claim at once). Long-running worker processes
pulling from the queue come with management in phase 3.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from colony.agents import JobSpec, run_executor, run_tester
from colony.failures import classify
from colony.gpu import GpuGate
from colony.logs import EventLog
from colony.manager import Answer, Manager, Triage
from colony.models import Completion, ModelClient
from colony.progress import hold, load_job, save_job
from colony.sandbox import TestRun, autofix, lint
from colony.schemas import Question, Result, Role, TaskSpec, new_id
from colony.store import Store


class Stage(StrEnum):
    BUILD = "build"
    PROVE = "prove"
    DONE = "done"
    FAILED = "failed"
    BLOCKED = "blocked"  # waiting for the user to answer a worker's question


_NEXT: dict[Stage, frozenset[Stage]] = {
    Stage.BUILD: frozenset({Stage.PROVE, Stage.BUILD, Stage.FAILED, Stage.BLOCKED}),
    Stage.PROVE: frozenset({Stage.DONE, Stage.BUILD, Stage.FAILED}),
    Stage.DONE: frozenset(),
    Stage.FAILED: frozenset(),
    Stage.BLOCKED: frozenset(),
}


def _failure_excerpt(output: str, limit: int = 400) -> str:
    keep = [ln for ln in output.splitlines() if ln.startswith(("E ", "FAILED", "ERROR"))]
    return "\n".join(keep)[-limit:] or output[-limit:]


MAX_BUDGET = 6144  # the most an executor reply may use: NUM_CTX less a long prompt


@dataclass
class Round:
    n: int
    outcome: str  # "rejected" | "tests_failed" | "lint_failed" | "passed" | "asked"
    detail: str
    tokens_out: int
    model_ms: int
    test_passed: int = 0
    test_failed: int = 0


@dataclass
class JobReport:
    job_id: str
    name: str
    model: str
    stage: Stage = Stage.BUILD
    rounds: list[Round] = field(default_factory=list)
    wall_ms: int = 0
    workspace: str = ""
    question_id: str | None = None  # set when BLOCKED on a question for the user
    lint_issues: list[str] = field(default_factory=list)  # left over when DONE; [] = clean

    def move(self, to: Stage) -> None:
        if to not in _NEXT[self.stage]:
            raise RuntimeError(f"illegal stage change {self.stage} -> {to}")
        self.stage = to

    @property
    def tokens_out(self) -> int:
        return sum(r.tokens_out for r in self.rounds)


def _run_task(store: Store, role: Role, job_id: str, title: str, worker: str) -> str:
    task = TaskSpec(role=role, title=title, instructions=title, parent_id=job_id, max_attempts=1)
    return store.start(task, worker)


@dataclass(frozen=True)
class _Said:
    text: str
    via: str
    question_id: str | None = None


def _answer(
    ask: Callable[[Question], Answer] | None, parent: str, job: JobSpec, question: str
) -> _Said:
    if ask is None:
        return _Said("Nobody can answer right now. Make the most sensible choice.", "none")
    asked = Question(
        task_id=parent, asked_by=Role.EXECUTOR, question=question, context=job.spec[:2000]
    )
    ans = ask(asked)
    return _Said(ans.decision.answer, ans.via, ans.decision.question_id)


def _prove(
    store: Store, log: EventLog, job: JobSpec, ws: Path, parent: str, n: int
) -> tuple[TestRun, list[str]]:
    """The tests, and what the linter says if they pass."""
    tid = _run_task(store, Role.TESTER, parent, f"{job.name}: prove #{n}", "tester-1")
    fixed = autofix(ws, job.module)  # free: no model call for what ruff can fix
    run = run_tester(job, ws)
    store.complete(tid, "tester-1", Result(task_id=tid, ok=run.ok, output=run.output[-4000:]))
    log.emit(
        "test.run",
        level="info" if run.ok else "warn",
        agent="tester",
        task_id=tid,
        passed=run.passed,
        failed=run.failed,
        errors=run.errors,
        timed_out=run.timed_out,
        # what failed, briefly: the resolver and squad leads read causes from the log
        detail="" if run.ok else _failure_excerpt(run.output),
    )
    issues: list[str] = []
    if run.ok:
        issues = lint(ws, job.module).issues
        log.emit(
            "lint.run",
            level="info" if not issues else "warn",
            agent="tester",
            task_id=tid,
            fixed=fixed,
            issues=len(issues),
        )
    return run, issues


def _stuck(rounds: list[Round]) -> bool:
    """The same failure twice in a row. Of 106 more tries after that, 2 passed; after two
    different failures, 9 of 104 (every job up to 2026-12-25)."""
    if len(rounds) < 2:
        return False
    a, b = rounds[-2:]
    bad = ("rejected", "tests_failed")
    if a.outcome not in bad or a.outcome != b.outcome:
        return False
    kind = classify(b.detail)[0]
    return a.detail == b.detail or (kind != "other" and kind == classify(a.detail)[0])


@dataclass
class _Run:
    """One job on its way through the rounds. Each step says whether the job goes on."""

    job: JobSpec
    client: ModelClient
    model: str
    store: Store
    log: EventLog
    ws: Path
    parent: str
    report: JobReport
    max_rounds: int
    gate: GpuGate | None
    ask: Callable[[Question], Answer] | None
    feedback: str | None
    budget: int  # raised when a reply is cut off: retrying with the same cap can't work
    best: str | None = None  # last version that passed the tests

    @property
    def path(self) -> Path:
        return self.ws / f"{self.job.module}.py"

    def give_up(self) -> bool:
        """Out of rounds. Lint feedback must never make the result worse: if a version
        already passed the tests, put it back and finish with it."""
        if self.best is None:
            self.report.move(Stage.FAILED)
            return False
        self.path.write_text(self.best, encoding="utf-8")
        if self.report.stage is Stage.BUILD:
            self.report.move(Stage.PROVE)
        self.report.move(Stage.DONE)
        return False

    def again(self, n: int) -> bool:
        if n >= self.max_rounds or _stuck(self.report.rounds):
            return self.give_up()
        self.report.move(Stage.BUILD)
        return True

    def round(self, n: int) -> bool:
        title = f"{self.job.name}: build #{n}"
        tid = _run_task(self.store, Role.EXECUTOR, self.parent, title, "executor-1")
        hold(self.store, self.gate)  # wait while paused, and yield the GPU to games
        ex = run_executor(
            self.client, self.model, self.job, self.ws, self.feedback, max_tokens=self.budget
        )
        c = ex.completion
        if c.truncated and self.budget < MAX_BUDGET:
            self.budget = min(MAX_BUDGET, self.budget * 2)
            self.log.emit(
                "budget.raised",
                agent="executor",
                task_id=tid,
                job=self.job.name,
                to=self.budget,
            )
        self.log.emit(
            "model.call",
            agent="executor",
            task_id=tid,
            model=self.model,
            latency_ms=c.latency_ms,
            load_ms=c.load_ms,
            tokens_out=c.tokens_out,
        )
        if ex.question is not None:
            return self.asked(n, tid, ex.question, c)
        if ex.problems:
            return self.rejected(n, tid, "; ".join(ex.problems), c)
        done = Result(task_id=tid, ok=True, output=ex.code[:20000])
        self.store.complete(tid, "executor-1", done)
        self.report.move(Stage.PROVE)
        return self.proved(n, c)

    def asked(self, n: int, tid: str, question: str, c: Completion) -> bool:
        said = Result(task_id=tid, ok=True, output=f"QUESTION: {question}")
        self.store.complete(tid, "executor-1", said)
        self.log.emit("worker.asked", agent="executor", task_id=tid, question=question[:300])
        answer = _answer(self.ask, self.parent, self.job, question)
        for_user = answer.via == "user"
        told = question if for_user else f"{question} -> {answer.text}"
        self.report.rounds.append(Round(n, "asked", told, c.tokens_out, c.latency_ms))
        if for_user:
            if self.best is not None:  # a lint retry asked: finish with what passed
                return self.give_up()
            self.report.question_id = answer.question_id
            self.report.move(Stage.BLOCKED)
            return False
        self.feedback = (
            f"You asked: {question}\nAnswer ({answer.via}): {answer.text}\nNow write the module."
        )
        return self.again(n)

    def rejected(self, n: int, tid: str, detail: str, c: Completion) -> bool:
        self.store.fail(tid, "executor-1", detail)
        self.log.emit(
            "sandbox.rejected", level="warn", agent="executor", task_id=tid, detail=detail
        )
        self.report.rounds.append(Round(n, "rejected", detail, c.tokens_out, c.latency_ms))
        self.feedback = f"The sandbox rejected your code before running it: {detail}"
        return self.again(n)

    def proved(self, n: int, c: Completion) -> bool:
        run, issues = _prove(self.store, self.log, self.job, self.ws, self.parent, n)
        if run.ok:
            self.best = self.path.read_text(encoding="utf-8")
            self.report.lint_issues = issues
        outcome = "tests_failed" if not run.ok else "lint_failed" if issues else "passed"
        detail = run.output[-1500:] if not run.ok else "\n".join(issues)
        bad = run.failed + run.errors
        self.report.rounds.append(
            Round(n, outcome, detail, c.tokens_out, c.latency_ms, run.passed, bad)
        )
        if run.ok and (not issues or n == self.max_rounds):
            self.report.move(Stage.DONE)
            return False
        if run.ok:
            listed = "\n".join(issues[:20])
            self.feedback = (
                "Your code passes the tests, but the linter and strict type checker found:\n"
                f"{listed}\nFix these without changing what the code does."
            )
        else:
            self.feedback = f"Your last version failed:\n{detail}"
        return self.again(n)


def run_job(
    job: JobSpec,
    *,
    client: ModelClient,
    model: str,
    store: Store,
    log: EventLog,
    workspaces: Path,
    max_rounds: int = 3,
    gate: GpuGate | None = None,
    initial_feedback: str | None = None,
    ask: Callable[[Question], Answer] | None = None,
    parent_id: str | None = None,
    resume: dict[str, Any] | None = None,
    checkpoint: Callable[[dict[str, Any]], None] | None = None,
) -> JobReport:
    """Build and prove one job. `checkpoint` is called with the job's state at the start of
    every round; `resume` is such a state, to carry on from instead of round 1."""
    start = time.perf_counter()
    report = JobReport(job_id=new_id(), name=job.name, model=model)
    ws = workspaces / f"{job.module}-{report.job_id[:8]}"
    ws.mkdir(parents=True)
    report.workspace = str(ws)
    log.emit("job.started", task_id=report.job_id, job=job.name, model=model)
    run = _Run(
        job, client, model, store, log, ws, parent_id or report.job_id, report,
        max_rounds, gate, ask, initial_feedback, job.max_tokens,
    )  # fmt: skip
    first = 1
    if resume:
        first = max(1, min(max_rounds, int(resume.get("round", 1))))
        run.feedback = resume.get("feedback", initial_feedback)
        run.best = resume.get("best")
        run.budget = int(resume.get("budget", job.max_tokens))
        if run.best:
            run.path.write_text(run.best, encoding="utf-8")
        log.emit("job.resumed", task_id=report.job_id, job=job.name, round=first)

    for n in range(first, max_rounds + 1):
        if checkpoint:  # everything needed to carry on from here, should we be stopped
            state = {"round": n, "feedback": run.feedback, "best": run.best, "budget": run.budget}
            checkpoint(state)
        if not run.round(n):
            break

    report.wall_ms = int((time.perf_counter() - start) * 1000)
    log.emit(
        "job.finished",
        level="info" if report.stage is Stage.DONE else "warn",
        task_id=report.job_id,
        job=job.name,
        stage=report.stage.value,
        rounds=len(report.rounds),
        wall_ms=report.wall_ms,
    )
    return report


@dataclass
class ManagedRun:
    """A job plus whatever the manager did when it failed."""

    reports: list[JobReport]
    triages: list[Triage]

    @property
    def final(self) -> JobReport:
        return self.reports[-1]


def run_managed_job(
    job: JobSpec,
    *,
    manager: Manager,
    client: ModelClient,
    model: str,
    store: Store,
    log: EventLog,
    workspaces: Path,
    max_rounds: int = 3,
    gate: GpuGate | None = None,
    parent_id: str | None = None,
) -> ManagedRun:
    """Run a job; if it fails, let the manager decide whether to retry, and how."""
    run = ManagedRun([], [])
    feedback: str | None = None
    saved = load_job(store, parent_id) if parent_id else None
    first = 0
    if saved:  # this job was stopped part-way: carry on from its checkpoint
        first = min(2, int(saved.get("attempt", 0)))
        feedback = saved.get("feedback")
        model = str(saved.get("model", model))
    for attempt in range(first, 3):

        def save(
            state: dict[str, Any], attempt: int = attempt, fb: str | None = feedback, m: str = model
        ) -> None:
            if parent_id:
                save_job(
                    store,
                    parent_id,
                    {"attempt": attempt, "model": m, "feedback": fb, "job": state},
                )

        report = run_job(
            job,
            client=client,
            model=model,
            store=store,
            log=log,
            workspaces=workspaces,
            max_rounds=max_rounds,
            gate=gate,
            initial_feedback=feedback,
            ask=manager.answer,
            parent_id=parent_id,
            resume=saved["job"] if saved and attempt == first and saved.get("job") else None,
            checkpoint=save,
        )
        run.reports.append(report)
        if report.stage in (Stage.DONE, Stage.BLOCKED):
            break
        t = manager.triage(job.name, job.spec, report.rounds, attempt, model)
        run.triages.append(t)
        if t.action == "ask_user":
            break
        last = report.rounds[-1].detail if report.rounds else ""
        feedback = f"Your last version failed:\n{last}"
        if t.hint:
            feedback += f"\n\nManager's note: {t.hint}"
        if t.action == "retry_bigger" and t.model:
            model = t.model
    return run
