"""The improvement loop: when nothing else is going on, Colony works on itself. Once a day
it reviews its own architecture (`architect`) and how easy the dashboard is to use
(`ui_team`), after an hour idle it experiments to get faster (`optimize`), then it tests its
teams and works on the weakest (`coach`), and otherwise management improves the art.

Every check it asks, in code (free): is Colony paused, does a game have the GPU, are jobs
on the queue, is a plan already running (someone's `colony direct`)? If any is true it
waits. Otherwise it finishes a stopped plan first, then picks the slots that went longest
without getting better and runs one planning round on them with the Director.

What it learns about each slot is kept in the store, so a restart picks up where it was:
a slot that keeps missing (no adoption) backs off, for up to a day, so the GPU goes to work
that is more likely to pay off. Forcing a try every idle hour made 80% of runs change nothing.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from colony.logs import EventLog
from colony.progress import expected, paused
from colony.store import Store

ALIVE_KEY = "plan:alive"  # the Director's heartbeat, a timestamp
ALIVE_S = 1800.0  # a plan quiet this long has stopped (one gated proposal can take ~15 min)
HISTORY_KEY = "improve:slots"
STATUS_KEY = "improve:status"  # what the loop is doing, for the dashboard
MISSES_BEFORE_BACKOFF = 3
BACKOFF_S = 6 * 3600.0  # doubles with each further miss, up to a day
MAX_BACKOFF_S = 24 * 3600.0
RESTING = "the teams are tested, and every art slot is resting after misses"
RETRY_S = 6 * 3600.0  # after a side job crashes, so everything else still gets its turn
MODELS_DOWN = "Ollama isn't running: start it to continue"

# A run: (slots, resume) -> the rounds each slot was adopted in. `slots` is None to resume.
Start = Callable[[list[str] | None, bool], dict[str, list[int]]]


class Gate(Protocol):
    def tick(self) -> bool: ...


class SideJob(Protocol):
    """Work on Colony itself, done when idle: a review, an experiment, a UI check."""

    label: str  # what it is doing, for the dashboard

    def due(self, now: float, idle_since: float) -> bool: ...
    def trial(self, now: float) -> str: ...


def plan_alive(store: Store) -> bool:
    raw = store.kv_get(ALIVE_KEY)
    try:
        return bool(raw) and store.clock() - float(raw or 0) < ALIVE_S
    except ValueError:
        return False


def busy(store: Store, gate: Gate | None, stopped_plan: bool = False) -> str | None:
    """Why Colony is not idle, or None. Cheapest checks first; the GPU last (a probe).
    With a stopped plan, jobs on the queue are what it left behind: only resuming it gets
    them built, so waiting for them would never end."""
    if paused(store):
        return "paused"
    if plan_alive(store):
        return "a plan is running"
    if expected(store):
        return "someone is at the chat"
    counts = store.counts()
    if not stopped_plan and (n := counts.get("queued", 0) + counts.get("running", 0)):
        return f"{n} job{'s' if n != 1 else ''} on the queue"
    if gate is not None and not gate.tick():
        return "the GPU is busy"
    return None


def status(store: Store, home: Path) -> dict[str, Any]:
    """What the loop and any running plan are doing now, for the History tab."""
    raw = store.kv_get(STATUS_KEY)
    try:
        loop = json.loads(raw) if raw else None
    except ValueError:
        loop = None
    plan = None
    try:
        saved = json.loads((home / "plans" / "current.json").read_text(encoding="utf-8"))
        plan = {k: saved.get(k) for k in ("stamp", "start", "round", "rounds", "slots")}
    except (OSError, ValueError):
        pass
    return {"loop": loop, "plan": plan, "plan_running": plan_alive(store)}


def _wait_s(misses: int) -> float:
    if misses < MISSES_BEFORE_BACKOFF:
        return 0.0
    return min(BACKOFF_S * 2 ** (misses - MISSES_BEFORE_BACKOFF), MAX_BACKOFF_S)


def pick(history: dict[str, dict[str, Any]], slots: list[str], k: int, now: float) -> list[str]:
    """Up to `k` slots, those that went longest without getting better first (never improved,
    then never tried), skipping slots backing off after repeated misses."""

    def h(s: str) -> dict[str, Any]:
        return history.get(s, {})

    ready = [
        s for s in slots if now - float(h(s).get("last_try", 0)) >= _wait_s(h(s).get("misses", 0))
    ]
    ready.sort(key=lambda s: (float(h(s).get("last_adopted", 0)), float(h(s).get("last_try", 0))))
    return ready[:k]


@dataclass
class Improver:
    store: Store
    log: EventLog
    home: Path
    gate: Gate | None
    start: Start
    slots: list[str]
    per_run: int = 3  # slots per run: a round is one job per slot, built two at a time
    cooldown_s: float = 300.0  # rest between runs, so the PC isn't always at full load
    every_s: float = 60.0
    side_jobs: list[SideJob] = field(default_factory=list)  # tried in this order, before the art
    models_up: Callable[[], bool] | None = None  # does the model server answer?
    stop: threading.Event = field(default_factory=threading.Event)
    _not_before: dict[str, float] = field(default_factory=dict)  # side jobs that crashed
    _last_run: float = -1e18
    _waiting: str | None = None

    def history(self) -> dict[str, dict[str, Any]]:
        raw = self.store.kv_get(HISTORY_KEY)
        if raw:
            return dict(json.loads(raw))
        # first start: a slot's art file was written when its art was last adopted
        art = self.home / "art"
        return {
            s: {"last_adopted": (art / f"{s}.json").stat().st_mtime}
            for s in self.slots
            if (art / f"{s}.json").exists()
        }

    def _record(self, adopted: dict[str, list[int]], now: float) -> None:
        hist = self.history()
        for slot, rounds in adopted.items():
            h = hist.setdefault(slot, {})
            h["last_try"] = now
            h["tries"] = h.get("tries", 0) + 1
            if rounds:
                h["last_adopted"], h["misses"] = now, 0
                h["adoptions"] = h.get("adoptions", 0) + len(rounds)
            else:
                h["misses"] = h.get("misses", 0) + 1
        self.store.kv_set(HISTORY_KEY, json.dumps(hist))

    def _status(self, state: str, text: str) -> None:
        self.store.kv_set(
            STATUS_KEY, json.dumps({"state": state, "text": text, "ts": self.store.clock()})
        )

    def _wait(self, reason: str, level: str = "info") -> str:
        self._status("waiting", reason)
        if reason != self._waiting:  # one event per change, not one a minute
            self.log.emit("improve.waiting", level=level, agent="manager", reason=reason)
        self._waiting = reason
        return reason

    def step(self) -> str:
        """One check. Runs a plan if Colony is idle (blocking until it ends) and says what it
        did, or why it waited."""
        saved = (self.home / "plans" / "current.json").exists()
        if why := busy(self.store, self.gate, stopped_plan=saved):
            return self._wait(why)
        if self.models_up is not None and not self.models_up():
            return self._wait(MODELS_DOWN, "warn")
        now = self.store.clock()
        if not saved and now - self._last_run < self.cooldown_s:
            return self._wait("resting after the last run")
        if not saved:
            for job in self.side_jobs:
                rested = now >= self._not_before.get(job.label, 0)
                if rested and job.due(now, self.store.last_activity()):
                    return self._side_job(job, now)
        chosen = None
        if not saved:
            chosen = pick(self.history(), self.slots, self.per_run, now)
        if chosen == []:
            return self._wait(RESTING)
        self._waiting = None
        what = "finishing the stopped plan" if chosen is None else "improving " + ", ".join(chosen)
        self.log.emit("improve.started", agent="manager", slots=chosen, resume=saved)
        self._status("running", what)
        try:
            adopted = self.start(chosen, saved)
        finally:
            self._last_run = self.store.clock()
        self._record(adopted, self._last_run)
        self.log.emit("improve.finished", agent="manager", adopted=adopted)
        return what

    def _side_job(self, job: SideJob, now: float) -> str:
        self._waiting = None
        self._status("running", job.label)
        try:
            return job.trial(now)
        except Exception:
            self._not_before[job.label] = now + RETRY_S
            raise
        finally:
            self._last_run = self.store.clock()

    def run_forever(self) -> None:
        while not self.stop.is_set():
            try:
                self.step()
            except Exception as exc:  # one bad run is logged; the loop keeps going
                self.log.emit("improve.error", level="error", agent="manager", error=repr(exc))
            # in short steps: on Windows a long wait only notices Ctrl+C when it is over
            end = time.monotonic() + self.every_s
            while (left := end - time.monotonic()) > 0 and not self.stop.wait(min(left, 1.0)):
                pass
