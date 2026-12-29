"""`colony up`: one command that starts everything Colony needs and keeps it running.

It starts the model server (when none answers), the dashboard, the front desk and the
improvement loop as separate programs, and starts any of them again when it stops: after 5 s,
then 10, 20 ... up to 5 minutes while it keeps failing. A program that ran for 10 minutes
counts as healthy again. Ctrl+C stops all of them.

When Colony has merged a change to itself, `update` moves to the new code and this restarts the
programs on it, watches them, and goes back if they don't hold.
"""

from __future__ import annotations

import contextlib
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Protocol

from colony.github import GitError
from colony.logs import EventLog
from colony.update import WATCH_S, Updater

FIRST_WAIT_S = 5.0
MAX_WAIT_S = 300.0
HEALTHY_S = 600.0
MOST_BYTES = 20 * 1024 * 1024  # of what a program printed


def only_one(path: Path) -> IO[bytes] | None:
    """Holds the file for as long as this program lives, or None if another one does. Two of
    them would do every job twice. The system lets go of it however the program ends."""
    held = open(path, "a+b")  # noqa: SIM115
    try:
        if sys.platform == "win32":
            import msvcrt

            held.seek(0)
            msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        held.close()
        return None
    return held


def roll(path: Path) -> None:
    """Start a new file when a program is started and its output got large, and keep the last one.
    Ollama's had grown to 186 MB in three days."""
    if path.exists() and path.stat().st_size > MOST_BYTES:
        with contextlib.suppress(OSError):  # still open somewhere: next time
            path.replace(path.with_name(path.name + ".1"))


class Proc(Protocol):
    def poll(self) -> int | None: ...
    def kill(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...


@dataclass
class Program:
    name: str
    start: Callable[[], Proc]
    already_up: Callable[[], bool] = lambda: False  # someone else runs it: leave it alone
    healthy: Callable[[], bool] = lambda: True  # does it do its work?
    ours: bool = True  # runs Colony's own code, so new code means a restart
    proc: Proc | None = None
    started: float = 0.0
    wait_s: float = FIRST_WAIT_S
    retry_at: float = 0.0


@dataclass
class Supervisor:
    log: EventLog
    programs: list[Program]
    clock: Callable[[], float]
    updater: Updater | None = None
    asked_to_stop: Callable[[], bool] = lambda: False  # `colony down`
    interrupt: Callable[[], None] = lambda: None  # Ctrl+C for every program
    stop: threading.Event = field(default_factory=threading.Event)
    _watching: float | None = field(default=None, init=False)  # new code is on trial until then

    def tick(self) -> None:
        now = self.clock()
        if self.updater is not None:
            try:
                self._update(self.updater, now)
            except (GitError, subprocess.SubprocessError) as exc:  # the programs go on
                self.log.emit("up.error", level="error", error=repr(exc)[:300])
        for p in self.programs:
            if p.proc is not None:
                code = p.proc.poll()
                if code is None:
                    if now - p.started >= HEALTHY_S:
                        p.wait_s = FIRST_WAIT_S
                    continue
                p.proc, p.retry_at = None, now + p.wait_s
                self.log.emit(
                    "up.stopped", level="error", program=p.name, code=code, retry_s=p.wait_s
                )
                p.wait_s = min(p.wait_s * 2, MAX_WAIT_S)
            if now < p.retry_at or p.already_up():
                continue
            try:
                p.proc, p.started = p.start(), now
            except OSError as exc:
                p.retry_at = now + p.wait_s
                p.wait_s = min(p.wait_s * 2, MAX_WAIT_S)
                self.log.emit("up.failed", level="error", program=p.name, error=repr(exc)[:300])
                continue
            self.log.emit("up.started", program=p.name)

    def _update(self, updater: Updater, now: float) -> None:
        if self._watching is None:
            if updater.take():
                self._restart()
                self._watching = now + WATCH_S
            return
        mine = [p for p in self.programs if p.ours]
        stopped = [p.name for p in mine if p.proc is not None and p.proc.poll() is not None]
        silent = [p.name for p in mine if not p.healthy()] if now >= self._watching else []
        if bad := stopped or silent:
            self._watching = None
            updater.back(f"stopped or not answering on the new code: {', '.join(bad)}")
            self._restart()
        elif now >= self._watching:
            self._watching = None
            updater.fine()

    def _restart(self) -> None:
        """Nothing is running that this cuts off: the updater waited for that."""
        for p in self.programs:
            if p.ours and p.proc is not None:
                if p.proc.poll() is None:
                    p.proc.kill()
                    p.proc.wait(timeout=30)
                p.proc, p.retry_at, p.wait_s = None, 0.0, FIRST_WAIT_S

    def run(self, every_s: float = 2.0) -> None:
        try:
            while not self.stop.is_set():
                if self.asked_to_stop():
                    self.interrupt()
                    break
                self.tick()
                self.stop.wait(every_s)
        finally:
            self.close()

    def close(self, grace_s: float = 20.0) -> None:
        """Ctrl+C reaches every program in the terminal, so they are already saving their work:
        give them time, and stop only what is still there afterwards."""
        running = [p.proc for p in self.programs if p.proc and p.proc.poll() is None]
        for proc in running:
            try:
                proc.wait(timeout=grace_s)
            except subprocess.TimeoutExpired:
                proc.kill()
