"""Colony moves to its own new code, and back if that doesn't start.

The builder asks for it after merging a change (`ask`); `colony up` does it, as the one program
that outlives the others. In order:

1. Wait until no request, job or plan is running.
2. Fetch the branch the running code is on. Nothing happens if the checkout has changes of its
   own, if it can't simply be moved forward, or if packages changed: installing is the user's.
3. Move forward, and import every module in a program of its own. If one fails, go back.
4. Restart the programs and watch them for `WATCH_S`. If one stops or doesn't answer, go back
   and restart again.

Going back leaves the checkout on the old commit without a branch, so the builder stops too:
nothing more is merged until somebody has looked.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from colony.github import GitError, run
from colony.logs import EventLog
from colony.store import Store

WANTED_KEY = "update:wanted"
LAST_KEY = "update:last"
WATCH_S = 180.0
RETRY_S = 3600.0
PACKAGES = frozenset({"pyproject.toml", "uv.lock"})

_IMPORT_ALL = """import importlib, pkgutil, colony
for m in pkgutil.walk_packages(colony.__path__, "colony."):
    if not m.name.endswith("__main__"):
        importlib.import_module(m.name)
import colony.__main__"""


def ask(store: Store) -> None:
    store.kv_set(WANTED_KEY, json.dumps(store.clock()))


def wanted(store: Store) -> bool:
    return store.kv_get(WANTED_KEY) is not None


def last(store: Store) -> dict[str, Any] | None:
    """What became of the last update, for the dashboard."""
    raw = store.kv_get(LAST_KEY)
    return dict(json.loads(raw)) if raw else None


def imports(checkout: Path) -> str:
    """Why the code there can't start, or ""."""
    argv = [sys.executable, "-c", _IMPORT_ALL]
    try:
        done = subprocess.run(argv, cwd=checkout, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return "importing it took too long"
    return "" if done.returncode == 0 else done.stderr.strip()[-600:]


@dataclass
class Updater:
    store: Store
    log: EventLog
    checkout: Path
    quiet: Callable[[], bool]  # nothing is running that a restart would cut off
    starts: Callable[[Path], str] = imports
    _old: str = ""
    _not_before: float = 0.0

    def _say(self, state: str, text: str) -> None:
        level = {"undone": "error", "waiting": "warn"}.get(state, "info")
        self.log.emit(f"update.{state}", level=level, text=text[:600])
        said = {"state": state, "text": text[:300], "ts": self.store.clock()}
        self.store.kv_set(LAST_KEY, json.dumps(said))

    def _git(self, *args: str) -> str:
        return run(self.checkout, "git", *args)

    def take(self) -> bool:
        """Moves to the new code when asked to. True if the programs must be restarted."""
        now = self.store.clock()
        if not wanted(self.store) or now < self._not_before or not self.quiet():
            return False
        self._not_before = now + RETRY_S
        try:
            why = self._move()
        except GitError as e:
            why = str(e)
        if why:
            self._say("waiting", why)
            return False
        self._not_before = 0.0
        self.store.kv_drop(WANTED_KEY)
        new = self._git("rev-parse", "HEAD")
        if new == self._old:
            return False
        if why := self.starts(self.checkout):
            self.back(f"the new code doesn't start: {why}")
            return False
        self._say("taken", f"{self._old[:7]} to {new[:7]}")
        return True

    def _move(self) -> str:
        if self._git("status", "--porcelain", "--untracked-files=no"):
            return "the code on this PC has changes of its own"
        branch = self._git("rev-parse", "--abbrev-ref", "HEAD")
        if branch == "HEAD":
            return "the code on this PC isn't on a branch"
        self._old = self._git("rev-parse", "HEAD")
        self._git("fetch", "-q", "origin", branch)
        changed = set(self._git("diff", "--name-only", "HEAD", "FETCH_HEAD").splitlines())
        if changed & PACKAGES:
            return "the new code needs other packages: update and restart by hand"
        self._git("pull", "-q", "--ff-only", "origin", branch)
        return ""

    def back(self, why: str) -> None:
        self._git("checkout", "-q", "--detach", self._old)
        self._say("undone", why)

    def fine(self) -> None:
        self._say("fine", f"running {self._git('rev-parse', 'HEAD')[:7]}")
