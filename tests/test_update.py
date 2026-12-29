"""Colony moves to its own new code, and back when that doesn't hold."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from colony import update
from colony.logs import EventLog, read_events
from colony.store import Store
from colony.up import Program, Supervisor
from colony.update import WATCH_S, Updater

from .test_up import FakeProc


def git(cwd: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@localhost"]
    out = subprocess.run(["git", *who, *args], cwd=cwd, check=True, capture_output=True, text=True)
    return out.stdout.strip()


class Place:
    """A checkout, and a second one that puts new code on its branch."""

    def __init__(self, folder: Path) -> None:
        git(folder, "init", "-q", "--bare", "far.git")
        self.mine, self.theirs = folder / "mine", folder / "theirs"
        for f in (self.mine, self.theirs):
            git(folder, "clone", "-q", "far.git", f.name)
        self.new("a.py", "1", self.mine)
        git(self.theirs, "fetch", "-q")
        git(self.theirs, "checkout", "-q", "work")

    def new(self, name: str, text: str, where: Path | None = None) -> None:
        where = where or self.theirs
        if where == self.mine:
            git(where, "checkout", "-q", "-b", "work")
        (where / name).write_text(text, encoding="utf-8")
        git(where, "add", ".")
        git(where, "commit", "-q", "-m", name)
        git(where, "push", "-q", "origin", "work")

    def has(self) -> str:
        return (self.mine / "a.py").read_text(encoding="utf-8")


@pytest.fixture
def place(tmp_path: Path) -> Place:
    return Place(tmp_path)


def updater(
    store: Store, log: EventLog, place: Place, bad: str = "", quiet: bool = True
) -> Updater:
    return Updater(store, log, place.mine, lambda: quiet, lambda _: bad)


def state(store: Store) -> str:
    return str((update.last(store) or {}).get("state"))


def test_it_moves_only_when_asked_and_when_nothing_is_running(
    store: Store, log: EventLog, place: Place
) -> None:
    place.new("a.py", "2")
    assert not updater(store, log, place).take() and place.has() == "1"
    update.ask(store)
    assert not updater(store, log, place, quiet=False).take() and place.has() == "1"
    assert updater(store, log, place).take() and place.has() == "2"
    assert not update.wanted(store)
    assert git(place.mine, "rev-parse", "--abbrev-ref", "HEAD") == "work"


def test_code_that_does_not_start_is_never_run(store: Store, log: EventLog, place: Place) -> None:
    place.new("a.py", "2")
    update.ask(store)
    assert not updater(store, log, place, bad="SyntaxError").take()
    assert place.has() == "1" and state(store) == "undone"
    place.new("a.py", "3")
    update.ask(store)
    assert not updater(store, log, place).take() and place.has() == "1"  # until somebody looked


@pytest.mark.parametrize("why", ["changes of its own", "other packages", "git pull"])
def test_what_it_leaves_to_the_user(store: Store, log: EventLog, place: Place, why: str) -> None:
    place.new("uv.lock" if why == "other packages" else "b.py", "2")
    if why == "changes of its own":
        (place.mine / "a.py").write_text("mine", encoding="utf-8")
    elif why == "git pull":  # the two went different ways
        (place.mine / "c.py").write_text("mine", encoding="utf-8")
        git(place.mine, "add", ".")
        git(place.mine, "commit", "-q", "-m", "mine")
    before = git(place.mine, "rev-parse", "HEAD"), place.has()
    update.ask(store)
    assert not updater(store, log, place).take()
    assert (git(place.mine, "rev-parse", "HEAD"), place.has()) == before
    assert why in (update.last(store) or {})["text"] and update.wanted(store)


@pytest.mark.parametrize("trouble", ["", "stops", "silent"])
def test_new_code_is_on_trial(
    store: Store, log: EventLog, place: Place, clock, trouble: str
) -> None:
    made: list[FakeProc] = []
    models: list[FakeProc] = []

    def start(into: list[FakeProc]) -> FakeProc:
        into.append(FakeProc())
        return into[-1]

    old = Program("ollama", lambda: start(models), ours=False)
    mine = Program(
        "desk", lambda: start(made), healthy=lambda: trouble != "silent" or place.has() == "1"
    )
    sup = Supervisor(log, [old, mine], clock, updater(store, log, place))
    sup.tick()
    place.new("a.py", "2")
    update.ask(store)
    sup.tick()
    assert made[0].code == -9 and len(made) == 2 and place.has() == "2"
    if trouble == "stops":
        made[1].code = 1
        sup.tick()
    clock.advance(WATCH_S)
    sup.tick()
    assert place.has() == ("1" if trouble else "2")
    assert state(store) == ("undone" if trouble else "fine")
    assert len(made) == (3 if trouble else 2) and made[-1].code is None
    assert len(models) == 1 and models[0].code is None  # not our code: left running


def test_git_trouble_never_stops_the_programs(store: Store, log: EventLog, tmp_path: Path) -> None:
    class Broken(Updater):
        def take(self) -> bool:
            raise subprocess.TimeoutExpired("git", 1)

    proc = FakeProc()
    broken = Broken(store, log, tmp_path, lambda: True)
    sup = Supervisor(log, [Program("x", lambda: proc)], store.clock, broken)
    sup.tick()
    assert proc.code is None
    assert "up.error" in [e["event"] for e in read_events(log.path)[0]]


def test_this_code_starts() -> None:
    assert update.imports(Path(__file__).parents[1]) == ""
