"""Rule-based log reviewer. Runs nonstop at near-zero cost.

It reads only new log lines each tick and applies cheap rules. In a later phase, a
finding is what wakes the LLM side of the log-reviewer agent; the rules decide *whether*
something is wrong, the model only helps explain and fix it.
"""

from __future__ import annotations

import math
from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from colony.logs import Event, EventLog, read_events
from colony.store import Store

Severity = Literal["warn", "critical"]
_SELF_EVENT = "review.finding"


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: Severity
    key: str  # what it's about; (rule, key) is used to avoid repeating the same alert
    message: str
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ReviewerConfig:
    window_s: float = 300.0
    error_spike: int = 5
    repeat_failures: int = 3
    slow_call_ms: int = 30_000
    realert_after_s: float = 900.0


def _worked_ms(call: Event) -> int:
    """How long the model itself took. Loading is counted by the efficiency agent; here it once
    made up 18 of 31 "slow calls"."""
    return int(call.get("latency_ms") or 0) - int(call.get("load_ms") or 0)


def review_events(events: Iterable[Event], cfg: ReviewerConfig) -> list[Finding]:
    """Apply rules to events that are already limited to the review window."""
    findings: list[Finding] = []
    errors = 0
    failures: Counter[str] = Counter()
    for e in events:
        ev = e.get("event")
        if e.get("level") in ("error", "critical"):
            errors += 1
        error = str(e.get("error", ""))
        if ev == "policy.refused" or error.startswith("PolicyViolation"):
            what = e.get("rule") or error
            findings.append(
                Finding(
                    "policy_violation",
                    "critical",
                    f"{e.get('agent')}:{what}",
                    f"{e.get('agent')} was refused by a ground rule: {what}",
                    {"event": e},
                )
            )
        elif ev == "log.malformed":
            findings.append(
                Finding("malformed_log", "warn", "log", "unparseable log line", {"event": e})
            )
        elif ev == "worker.error" and e.get("task_id"):
            failures[str(e["task_id"])] += 1
        elif ev == "model.call" and _worked_ms(e) > cfg.slow_call_ms:
            findings.append(
                Finding(
                    "slow_model_call",
                    "warn",
                    str(e.get("model")),
                    f"model call took {_worked_ms(e)} ms",
                    {"event": e},
                )
            )
        elif ev == "claude.skipped":
            findings.append(
                Finding("claude_budget", "warn", "budget", f"Claude call denied: {e.get('reason')}")
            )
    if errors >= cfg.error_spike:
        findings.append(
            Finding("error_spike", "critical", "errors", f"{errors} errors in the last window")
        )
    for task_id, n in failures.items():
        if n >= cfg.repeat_failures:
            findings.append(
                Finding("repeat_failure", "warn", task_id, f"task {task_id} failed {n} times")
            )
    return findings


HEALTH_WINDOW_S = 86400.0  # health is about the last day, not everything that ever failed
MAX_FAILED = 0.25  # local models fail 6-19% of tasks on a normal day; retries cover those
MIN_FINISHED = 10  # fewer tasks than this say little about the rate


def recent_tasks(store: Store) -> dict[str, Any]:
    """How the last day's tasks ended."""
    finished, failed = store.finished_since(store.clock() - HEALTH_WINDOW_S)
    return {
        "hours": round(HEALTH_WINDOW_S / 3600),
        "finished": finished,
        "failed": failed,
        "rate": round(failed / finished, 2) if finished else 0.0,
    }


def failing(recent: dict[str, Any]) -> bool:
    return bool(recent["finished"] >= MIN_FINISHED and recent["rate"] > MAX_FAILED)


def review_store(store: Store) -> list[Finding]:
    findings: list[Finding] = []
    recent = recent_tasks(store)
    if failing(recent):
        findings.append(
            Finding(
                "dead_tasks",
                "warn",
                f"dead:{store.counts()['dead']}",  # the total only grows: new failures, new key
                f"{recent['failed']} of {recent['finished']} tasks ran out of attempts in the "
                f"last {recent['hours']} hours",
            )
        )
    if stuck := store.expired_running():
        findings.append(Finding("stuck_tasks", "warn", "stuck", f"{stuck} task(s) lease expired"))
    return findings


class LogReviewer:
    def __init__(self, log: EventLog, store: Store, config: ReviewerConfig | None = None):
        self.log = log
        self.store = store
        self.cfg = config or ReviewerConfig()
        self._offset = 0
        self._window: deque[Event] = deque()
        self._last_alert: dict[tuple[str, str], float] = {}
        self.recent: deque[Finding] = deque(maxlen=200)

    def run_once(self) -> list[Finding]:
        now = self.store.clock()
        events, self._offset = read_events(self.log.path, self._offset)
        for e in events:
            if e.get("event") == _SELF_EVENT:
                continue  # never react to our own alerts
            if not isinstance(e.get("ts"), int | float):
                e["ts"] = now
            self._window.append(e)
        cutoff = now - self.cfg.window_s
        while self._window and self._window[0]["ts"] < cutoff:
            self._window.popleft()

        new: list[Finding] = []
        for f in review_events(self._window, self.cfg) + review_store(self.store):
            fp = (f.rule, f.key)
            last = self._last_alert.get(fp)
            # dead tasks stay dead: that is news only when there are more of them
            wait = math.inf if f.rule == "dead_tasks" else self.cfg.realert_after_s
            if last is not None and now - last < wait:
                continue
            self._last_alert[fp] = now
            new.append(f)
            self.log.emit(
                _SELF_EVENT,
                level="warn" if f.severity == "warn" else "critical",
                agent="log_reviewer",
                rule=f.rule,
                key=f.key,
                message=f.message,
            )
        self.recent.extend(new)
        return new
