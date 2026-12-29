"""Structured event log: one JSON object per line, append-only.

Every agent action becomes one event, so the log reviewer can work with cheap rules
instead of an LLM reading raw text.
"""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

Event = dict[str, Any]
LOCK_S, LOCK_POLL_S = 10.0, 0.002

if sys.platform == "win32":
    import msvcrt

    @contextlib.contextmanager
    def _cross_process_lock(path: Path) -> Iterator[None]:
        """Windows "append" is seek-to-end then write, so two processes can write at the same
        offset and one line silently replaces the other. A lock byte in a side file makes
        each append whole."""
        with open(f"{path}.lock", "a+b") as lk:
            lk.seek(0)
            # LK_LOCK would wait a whole second between tries, and the agent with it
            for left in reversed(range(int(LOCK_S / LOCK_POLL_S))):
                try:
                    msvcrt.locking(lk.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if not left:
                        raise
                    time.sleep(LOCK_POLL_S)
            try:
                yield
            finally:
                lk.seek(0)
                msvcrt.locking(lk.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    @contextlib.contextmanager
    def _cross_process_lock(path: Path) -> Iterator[None]:
        """Appends are whole here without it, but not in order of time: another process can
        write between the look at the clock and the write."""
        with open(f"{path}.lock", "a+b") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)  # let go when the file is closed
            yield


class EventLog:
    def __init__(self, path: str | Path, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self._lock = threading.Lock()
        self.fields: dict[str, Any] = {}
        self.heard: Callable[[Event], None] | None = None  # who else wants every event

    def bind(self, **fields: Any) -> EventLog:
        """A log that adds `fields` (e.g. worker="w1") to every event it emits."""
        child = EventLog.__new__(EventLog)
        child.path, child.clock, child._lock = self.path, self.clock, self._lock
        child.fields, child.heard = {**self.fields, **fields}, self.heard
        return child

    def emit(
        self,
        event: str,
        *,
        level: str = "info",
        agent: str | None = None,
        task_id: str | None = None,
        **fields: Any,
    ) -> Event:
        record: Event = {
            "ts": 0.0,  # keeps its place in the line
            "level": level,
            "event": event,
            "agent": agent,
            "task_id": task_id,
            **self.fields,
            **fields,
        }
        with (
            self._lock,
            _cross_process_lock(self.path),
            self.path.open("a", encoding="utf-8") as fh,
        ):
            record["ts"] = self.clock()  # in turn, so the lines are in order of time
            fh.write(json.dumps(record, default=str, separators=(",", ":")) + "\n")
        if self.heard:
            self.heard(record)
        return record


def read_events(path: str | Path, offset: int = 0) -> tuple[list[Event], int]:
    """Read complete lines written after byte `offset`. Returns (events, new_offset).

    A half-written trailing line is left for the next call. Lines that aren't valid JSON
    objects come back as `log.malformed` events, since a broken log is itself a problem. They get
    the time of the line before: without one, a single such line stopped every agent that asks
    "since when?".
    """
    p = Path(path)
    if not p.exists():
        return [], 0
    size = p.stat().st_size
    if size < offset:  # file was rotated or truncated
        offset = 0
    with p.open("rb") as fh:
        fh.seek(offset)
        data = fh.read()
    end = data.rfind(b"\n")
    if end == -1:
        return [], offset
    events: list[Event] = []
    ts = 0.0
    for raw in data[: end + 1].splitlines():
        if not raw.strip():
            continue
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("ts", ts), int | float):
            events.append(parsed)
            ts = parsed.get("ts", ts)
        else:
            events.append(
                {
                    "ts": ts,
                    "level": "error",
                    "event": "log.malformed",
                    "raw": raw[:200].decode("utf-8", "replace"),
                }
            )
    return events, offset + end + 1


TAIL_BYTES = 256 * 1024
MAX_BYTES = 16 * 1024 * 1024


def tail_events(path: Path, max_bytes: int = TAIL_BYTES) -> list[Event]:
    """The events in the last `max_bytes` of the log, skipping the first partial line."""
    if not path.exists():
        return []
    size = path.stat().st_size
    start = max(0, size - max_bytes)
    if start:
        with path.open("rb") as fh:
            fh.seek(start)
            fh.readline()  # finish the cut-off line
            start = fh.tell()
    events, _ = read_events(path, start)
    return events


def read_since(path: Path, since: float) -> list[Event]:
    """Every event from `since` on, however much was logged: reads further back until it is
    covered. A fixed number of bytes is not a fixed amount of time, and one chatty agent once
    left the others seeing ten minutes instead of an hour."""
    if not path.exists():
        return []
    size = TAIL_BYTES
    while True:
        events = tail_events(path, size)
        first = float(events[0].get("ts", 0)) if events else 0.0
        if first < since or size >= MAX_BYTES or size >= path.stat().st_size:
            return [e for e in events if float(e.get("ts", since)) >= since]
        size *= 2
