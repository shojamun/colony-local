"""What one request is doing right now: its steps, the text being written, and the way to stop it.

The front desk and the dashboard are different programs, so this goes through the store: the desk
saves a snapshot a few times a second while it works, and the page's stream picks it up. The steps
come from the event log, which every agent writes to anyway.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from colony.logs import Event

STEPS = 60  # kept with an answer; a longer job drops its oldest
_WORDS = 160  # characters of a step


class Stopped(BaseException):
    """The user stopped this request. Not an Exception, so nobody takes it for a failed try and
    goes on."""


_STRING = re.compile(r'(?:[^"\\]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*')
_TEXT = re.compile(r'\s*\{\s*"text"\s*:\s*"')


def text_so_far(raw: str) -> str:
    """The "text" of a form that is still being filled in, or "" when it has none."""
    start = _TEXT.match(raw)
    whole = _STRING.match(raw, start.end()) if start else None
    if whole is None:
        return ""
    # half of a pair (an emoji still on its way) can't be sent anywhere
    return re.sub(r"[\ud800-\udfff]", "", json.loads(f'"{whole.group()}"', strict=False))


def in_words(e: Event) -> str:
    """A step for whoever is watching, or "" if it is nothing to them."""

    def of(key: str) -> str:
        return " ".join(str(e.get(key) or "").split())

    match e.get("event"):
        case "request.planned":
            return f"Plan: {of('plan')}"
        case "request.step":
            return f"{of('team').capitalize()} started"
        case "request.checking":
            return "Checking it against what you asked"
        case "crew.split" if len(e.get("pieces") or []) > 1:
            return f"Split into {len(e['pieces'])}: {', '.join(e['pieces'])}"
        case "crew.started":
            return f"Helper {of('helper')} started: {of('piece')}"
        case "crew.finished":
            return f"Helper {of('helper')} " + ("finished" if e.get("ok") else "couldn't do it")
        case "crew.reviewed" if e.get("again"):
            return "The lead wants a piece redone"
        case "code.ran":
            return "Ran a script" + ("" if e.get("ok") else ", which failed")
        case "web.gathered":
            return f"Read {of('url')}"
        case "web.refused":
            return f"Couldn't read {of('url')}"
        case "art.found":
            return f"Found a drawing: {of('name')}"
        case "order.returned":
            return f"Sent back: {of('reason')}"
        case "order.accepted":
            return f"Accepted: {of('piece')}"
        case "job.started":
            return f"Writing code with {of('model')}"
        case "test.run":
            bad = int(e.get("failed") or 0) + int(e.get("errors") or 0)
            return f"Tests: {of('passed') or 0} passed, {bad} failed"
    return ""


class Live:
    """Shared by everyone who works on the request, helpers on other threads included."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.stopped = threading.Event()
        self._lock = threading.Lock()
        self._begin()

    def _begin(self) -> None:
        self.began, self.steps, self.tokens = self.clock(), list[dict[str, Any]](), 0
        self._raw = self._text = self._by = ""
        self._seen: dict[str, Any] | None = None
        self._thread = threading.get_ident()

    def start(self) -> None:
        """A new request, on this thread."""
        with self._lock:
            self.stopped.clear()
            self._begin()

    # --- what the workers call ------------------------------------------------------------------

    def check(self) -> None:
        if self.stopped.is_set():
            raise Stopped

    def nap(self, seconds: float) -> None:
        """Sleep, but not through a stop."""
        if self.stopped.wait(seconds):
            raise Stopped

    def hear(self, raw: str) -> None:
        """A reply so far. Only the desk's own: several helpers at once would be a jumble."""
        if threading.get_ident() == self._thread:
            self._raw = raw

    def event(self, e: Event) -> None:
        with self._lock:
            if e.get("event") == "model.started":
                if threading.get_ident() == self._thread:
                    self._by = str(e.get("agent") or "")
            elif e.get("event") == "model.call":
                self.tokens += int(e.get("tokens_in") or 0) + int(e.get("tokens_out") or 0)
            elif said := in_words(e):
                if e.get("event") == "request.step":
                    self._raw = self._text = ""  # what the last team wrote is in its result
                self.steps.append({"ts": e.get("ts"), "text": said[:_WORDS]})
                del self.steps[:-STEPS]

    # --- what the desk saves --------------------------------------------------------------------

    def news(self) -> dict[str, Any] | None:
        """How it looks now, or None if that is what it was last time."""
        with self._lock:
            self._text = text_so_far(self._raw) or self._text
            now = {"steps": list(self.steps), "text": self._text, "tokens": self.tokens}
            now["by"] = self._by  # whose text it is
            if now == self._seen:
                return None
            self._seen = now
            return {**now, "began": self.began}
