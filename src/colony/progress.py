"""Pause and saved progress.

**Pause** is a flag in the store. Every agent checks it at safe points (before a model call,
before claiming a job) and waits there. A worker in the middle of a job keeps its lease
while it waits, so nothing is requeued or lost; `resume` lets everyone carry on.

**Saved progress** is a checkpoint per job, written at the start of every round: the round,
the feedback the worker will get, the best version that passed the tests, the reply budget.
A job that was stopped (killed, crashed, the PC slept or restarted) resumes from its
checkpoint when it is claimed again, instead of starting over. The director keeps its own
checkpoint file (see `planner.Director`).
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import sys
import threading
import time
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

from colony.logs import EventLog
from colony.store import Store

if TYPE_CHECKING:
    from colony.gpu import GpuGate

PAUSE_KEY = "colony:paused"
POLL_S = 2.0
_ES_CONTINUOUS, _ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
_awake = threading.local()


@contextlib.contextmanager
def awake(setter: Callable[[int], object] | None = None) -> Iterator[None]:
    """Keep the PC from going to sleep while a run works (the screen may still turn off).
    Windows only; elsewhere, and when the call fails, it does nothing. Windows keeps one
    setting per thread, so when these nest only the outermost one lets go."""
    if setter is None and sys.platform == "win32":  # mypy skips this branch off Windows
        setter = ctypes.windll.kernel32.SetThreadExecutionState
    if setter is None:
        yield
        return
    depth = getattr(_awake, "depth", 0)
    _awake.depth = depth + 1
    if not depth:
        setter(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
    try:
        yield
    finally:
        _awake.depth = depth
        if not depth:
            setter(_ES_CONTINUOUS)  # back to normal: the PC may sleep again


def paused(store: Store) -> dict[str, Any] | None:
    """The pause in force, or None. A timed pause counts as over once its time is up, so
    every agent carries on even if nothing is around to clear the flag."""
    raw = store.kv_get(PAUSE_KEY)
    if not raw:
        return None
    try:
        info = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(info, dict) or not info:
        return None
    until = info.get("until")
    if isinstance(until, int | float) and store.clock() >= until:
        return None
    return info


def pause(
    store: Store, log: EventLog, reason: str = "", by: str = "user", for_s: float | None = None
) -> bool:
    """Pause every agent; with `for_s`, Colony resumes on its own after that long.
    False if already paused."""
    if paused(store):
        return False
    now = store.clock()
    info: dict[str, Any] = {"since": now, "reason": reason, "by": by}
    if for_s:
        info["until"] = now + for_s
    store.kv_set(PAUSE_KEY, json.dumps(info))
    log.emit("colony.paused", reason=reason, by=by, until=info.get("until"))
    return True


def expire(store: Store, log: EventLog) -> bool:
    """Clear a timed pause whose time is up, and say so in the log. The control plane
    calls this every maintenance tick; agents already carried on via `paused()`."""
    raw = store.kv_get(PAUSE_KEY)
    if not raw or paused(store):
        return False
    with contextlib.suppress(ValueError):
        info = json.loads(raw)
        if isinstance(info, dict) and info.get("until"):
            store.kv_set(PAUSE_KEY, "")
            log.emit("colony.resumed", by="timer", paused_s=round(info["until"] - info["since"]))
            return True
    return False


def parse_duration(text: str) -> float:
    """'90s', '45m', '2h', '1d' or a bare number of minutes, as seconds."""
    text = text.strip().lower()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    mult = units.get(text[-1:]) if text else None
    value = float(text[:-1] if mult else text) * (mult or 60)
    if value <= 0:
        raise ValueError(f"duration must be positive: {text!r}")
    return value


def resume(store: Store, log: EventLog, by: str = "user") -> bool:
    """Let every agent carry on. False if not paused."""
    info = paused(store)
    if not info:
        return False
    store.kv_set(PAUSE_KEY, "")
    log.emit("colony.resumed", by=by, paused_s=round(store.clock() - float(info["since"])))
    return True


def hold(
    store: Store,
    gate: GpuGate | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Wait while Colony is paused, then while a game has the GPU. Call it at safe points:
    before a model call, before claiming work."""
    while paused(store):
        sleep(POLL_S)
    if gate is not None:
        gate.wait_until_clear()


# --- people first -----------------------------------------------------------------------

EXPECT_KEY, EXPECT_S = "desk:expected", 60.0


def expect(store: Store) -> None:
    """Someone is about to ask for something: the front desk loads its model, which can take half
    a minute, and Colony starts nothing for itself."""
    store.kv_set(EXPECT_KEY, str(store.clock()))


def expected(store: Store) -> float | None:
    """When someone was last about to ask, if that is only just now."""
    at = float(store.kv_get(EXPECT_KEY) or 0)
    return at if store.clock() - at < EXPECT_S else None


def let_people_first(store: Store, sleep: Callable[[float], None] = time.sleep) -> None:
    """Wait while somebody's request is worked on. There is one graphics card: another model on it
    takes a minute from whoever waits. A request nobody works on any more doesn't count."""
    while store.serving():
        sleep(POLL_S)


# --- job checkpoints --------------------------------------------------------------------


def _job_key(task_id: str) -> str:
    return f"ckpt:job:{task_id}"


def save_job(store: Store, task_id: str, state: dict[str, Any]) -> None:
    store.kv_set(_job_key(task_id), json.dumps({**state, "saved": store.clock()}))


def load_job(store: Store, task_id: str) -> dict[str, Any] | None:
    raw = store.kv_get(_job_key(task_id))
    if not raw:
        return None
    try:
        state = json.loads(raw)
    except ValueError:
        return None
    return state if isinstance(state, dict) else None


def clear_job(store: Store, task_id: str) -> None:
    store.kv_drop(_job_key(task_id))
