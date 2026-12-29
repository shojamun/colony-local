from __future__ import annotations

from colony.budget import ClaudeBudget
from colony.health import health_report, maintenance_tick
from colony.logs import EventLog, read_events
from colony.policy import PolicyViolation
from colony.reviewer import LogReviewer, ReviewerConfig
from colony.schemas import Result, Role, TaskSpec
from colony.store import Store


def rules(findings: list) -> set[str]:  # type: ignore[type-arg]
    return {f.rule for f in findings}


def test_read_events_handles_partial_and_malformed(log: EventLog) -> None:
    log.emit("a")
    with log.path.open("a", encoding="utf-8") as fh:
        fh.write("not json\n")
        fh.write('{"event": "partial"')  # writer mid-line
    events, off = read_events(log.path)
    assert [e["event"] for e in events] == ["a", "log.malformed"]
    with log.path.open("a", encoding="utf-8") as fh:
        fh.write("}\n")
    more, _ = read_events(log.path, off)
    assert [e["event"] for e in more] == ["partial"]


def test_error_spike_and_dedupe(log: EventLog, store: Store, clock) -> None:
    r = LogReviewer(log, store, ReviewerConfig(error_spike=3, realert_after_s=600))
    for _ in range(3):
        log.emit("worker.crash", level="error")
    assert "error_spike" in rules(r.run_once())
    log.emit("worker.crash", level="error")
    assert "error_spike" not in rules(r.run_once())  # same alert, not repeated
    clock.advance(601)
    for _ in range(3):
        log.emit("worker.crash", level="error")
    assert "error_spike" in rules(r.run_once())


def test_old_errors_leave_the_window(log: EventLog, store: Store, clock) -> None:
    r = LogReviewer(log, store, ReviewerConfig(error_spike=3, window_s=60))
    for _ in range(2):
        log.emit("x", level="error")
    r.run_once()
    clock.advance(120)
    log.emit("x", level="error")
    assert "error_spike" not in rules(r.run_once())


def test_policy_violation_is_critical(log: EventLog, store: Store) -> None:
    log.emit("policy.refused", level="warn", agent="manager", rule="no purchases")
    blocked = repr(PolicyViolation("push to protected ref not allowed: main"))
    log.emit("worker.error", level="error", agent="executor", error=blocked)
    found = LogReviewer(log, store).run_once()
    assert [(f.rule, f.severity) for f in found] == [("policy_violation", "critical")] * 2


def test_repeat_failures_slow_calls_and_budget(log: EventLog, store: Store) -> None:
    for _ in range(3):
        log.emit("worker.error", task_id="t1")
    log.emit("model.call", model="qwen", latency_ms=45_000)
    log.emit("claude.skipped", reason="daily share spent")
    assert {"repeat_failure", "slow_model_call", "claude_budget"} <= rules(
        LogReviewer(log, store).run_once()
    )


def test_a_call_that_waited_for_its_model_is_not_slow(log: EventLog, store: Store) -> None:
    log.emit("model.call", model="gemma", latency_ms=32_000, load_ms=30_000)
    assert LogReviewer(log, store).run_once() == []


def test_reviewer_ignores_its_own_findings(log: EventLog, store: Store) -> None:
    r = LogReviewer(log, store, ReviewerConfig(error_spike=1, realert_after_s=0))
    log.emit("x", level="error")
    r.run_once()
    r.run_once()
    # findings are logged at "critical" level; they must not feed back in as new errors
    assert [e["event"] for e in r._window] == ["x"]


def test_maintenance_requeues_expired_tasks(log: EventLog, store: Store, clock) -> None:
    tid = store.enqueue(
        TaskSpec(role=Role.EXECUTOR, title="t", instructions="x", timeout_s=5, max_attempts=1)
    )
    store.claim(Role.EXECUTOR, "w")
    clock.advance(10)
    r = LogReviewer(log, store)
    maintenance_tick(store, log, r)
    events, _ = read_events(log.path)
    assert any(e["event"] == "task.lease_expired" and e["task_id"] == tid for e in events)


def _run_tasks(store: Store, done: int, dead: int) -> None:
    for i in range(done + dead):
        tid = store.enqueue(
            TaskSpec(role=Role.EXECUTOR, title="t", instructions="x", max_attempts=1)
        )
        store.claim(Role.EXECUTOR, "w")
        if i < done:
            store.complete(tid, "w", Result(task_id=tid, ok=True))
        else:
            store.fail(tid, "w", "broken")


def test_health_only_counts_the_last_day(log: EventLog, store: Store, clock) -> None:
    r = LogReviewer(log, store)
    budget = ClaudeBudget(store)
    _run_tasks(store, done=5, dead=15)
    h = health_report(store, budget)
    assert h["status"] == "degraded"
    assert h["recent"] == {"hours": 24, "finished": 20, "failed": 15, "rate": 0.75}
    assert "dead_tasks" in rules(r.run_once())
    assert "dead_tasks" not in rules(r.run_once())  # said once, until there are more
    clock.advance(86401)  # a day later those failures are history
    assert health_report(store, budget)["status"] == "ok"
    assert "dead_tasks" not in rules(LogReviewer(log, store).run_once())


def test_a_few_failures_are_normal(log: EventLog, store: Store) -> None:
    _run_tasks(store, done=18, dead=3)  # local models fail some tasks; the pipeline retries
    assert health_report(store, ClaudeBudget(store))["status"] == "ok"
    assert "dead_tasks" not in rules(LogReviewer(log, store).run_once())
