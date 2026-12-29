"""Health report and the maintenance tick the control plane runs every few seconds."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from colony.budget import ClaudeBudget
from colony.gpu import GpuGate, read_gpu_state
from colony.logs import Event, EventLog
from colony.reviewer import Finding, LogReviewer, failing, recent_tasks
from colony.store import Store


def health_report(store: Store, budget: ClaudeBudget) -> dict[str, Any]:
    counts = store.counts()
    stuck = store.expired_running()
    recent = recent_tasks(store)
    return {
        "status": "degraded" if stuck or failing(recent) else "ok",
        "recent": recent,  # what the status is judged on
        "tasks": counts,  # since the beginning
        "stuck": stuck,
        "claude": budget.snapshot(),
        "gpu": read_gpu_state(store),
    }


def maintenance_tick(
    store: Store,
    log: EventLog,
    reviewer: LogReviewer | None = None,
    gate: GpuGate | None = None,
) -> list[Finding]:
    for task_id, status in store.requeue_expired():
        log.emit("task.lease_expired", level="warn", task_id=task_id, new_status=status.value)
    if gate:
        gate.tick()  # keeps gpu_state fresh and unloads our model when a game starts
    return reviewer.run_once() if reviewer else []


class Ticks(Protocol):
    def tick(self, now: float) -> object: ...


@dataclass
class Staff:
    """The always-on agents (squad leads, efficiency, resolver), each on its own cadence.
    One failing agent is logged and skipped; it never stops the others."""

    log: EventLog
    members: list[tuple[str, Ticks, float]]  # (name, agent, every_s)
    _last: dict[str, float] = field(default_factory=dict)

    def tick(self, now: float) -> None:
        for name, agent, every in self.members:
            if now - self._last.get(name, -1e18) < every:
                continue
            self._last[name] = now
            try:
                agent.tick(now)
            except Exception as exc:  # one agent's bug must not stop the rest
                self.log.emit("staff.error", level="error", agent=name, error=repr(exc)[:300])


SQUAD_FRESH_S = 900.0  # a lead repeats itself every 5 min; older news is stale


def staff_state(store: Store, events: list[Event], now: float) -> dict[str, Any]:
    """The dashboard's view of the always-on agents, from the store and recent events."""
    from colony import efficiency, lessons  # light imports, kept local to avoid cycles

    squads: dict[str, dict[str, Any]] = {}
    recent: dict[str, list[dict[str, Any]]] = {"quality": [], "resolver": [], "standup": []}
    for e in events:
        kind = e.get("event")
        if kind == "squad.update":  # latest per worker: team numbers get reused
            squads[str(e.get("worker") or e.get("agent"))] = {
                k: e.get(k) for k in ("team", "status", "job", "text", "ts")
            }
        elif kind == "quality.review":
            recent["quality"].append({k: e.get(k) for k in ("job", "score", "issues", "ts")})
        elif kind in ("resolver.resolved", "resolver.escalated"):
            recent["resolver"].append(
                {
                    "kind": kind.split(".")[1],
                    **{k: e.get(k) for k in ("signature", "seen", "audience", "lesson", "ts")},
                }
            )
        elif kind == "plan.standup":
            recent["standup"].append({k: e.get(k) for k in ("round", "text", "ts")})
    return {
        "squads": sorted(
            (
                q
                for q in squads.values()
                if q["status"] != "off duty" and now - float(q["ts"] or 0) < SQUAD_FRESH_S
            ),
            key=lambda q: q["team"] or 0,
        ),
        "efficiency": efficiency.latest(store),
        "lessons": {a: lessons.lessons(store, a) for a in lessons.AUDIENCES},
        **{k: v[-5:][::-1] for k, v in recent.items()},
    }
