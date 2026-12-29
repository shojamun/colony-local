"""`colony up` keeps its programs running."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from colony import up
from colony.logs import EventLog, read_events
from colony.up import FIRST_WAIT_S, HEALTHY_S, Program, Supervisor, only_one


class FakeProc:
    def __init__(self, saves: bool = True) -> None:
        self.saves = saves
        self.code: int | None = None

    def poll(self) -> int | None:
        return self.code

    def kill(self) -> None:
        self.code = -9

    def wait(self, timeout: float | None = None) -> int:
        if self.code is None and not self.saves:
            raise subprocess.TimeoutExpired("x", timeout or 0)
        self.code = self.code or 0
        return self.code


def test_a_program_that_stops_is_started_again_waiting_longer_each_time(
    log: EventLog, clock
) -> None:
    made: list[FakeProc] = []
    p = Program("x", lambda: made.append(FakeProc()) or made[-1])  # type: ignore[func-returns-value]
    s = Supervisor(log, [p], clock)
    s.tick()
    for wait in (FIRST_WAIT_S, FIRST_WAIT_S * 2):
        n = len(made)
        made[-1].code = 1
        s.tick()
        clock.advance(wait - 1)
        s.tick()
        assert len(made) == n
        clock.advance(1)
        s.tick()
        assert len(made) == n + 1
    clock.advance(HEALTHY_S)
    s.tick()
    assert p.wait_s == FIRST_WAIT_S  # it has been fine for a while
    s.close()
    assert made[-1].code == 0
    assert "up.stopped" in [e["event"] for e in read_events(log.path)[0]]


def test_stopping_lets_programs_finish_and_only_then_forces_them(log: EventLog, clock) -> None:
    good, hung = FakeProc(), FakeProc(saves=False)
    s = Supervisor(log, [Program("good", lambda: good), Program("hung", lambda: hung)], clock)
    s.tick()
    s.close()
    assert (good.code, hung.code) == (0, -9)


def test_a_program_someone_else_runs_is_left_alone(log: EventLog, clock) -> None:
    up = [True]
    made: list[FakeProc] = []
    p = Program("x", lambda: made.append(FakeProc()) or made[-1], lambda: up[0])  # type: ignore[func-returns-value]
    s = Supervisor(log, [p], clock)
    s.tick()
    assert not made
    up[0] = False
    s.tick()
    assert len(made) == 1


def test_one_that_cannot_start_does_not_stop_the_others(log: EventLog, clock) -> None:
    def broken() -> FakeProc:
        raise OSError("blocked")

    ok = Program("ok", FakeProc)
    Supervisor(log, [Program("broken", broken), ok], clock).tick()
    assert ok.proc is not None


def test_only_one_colony_runs_at_a_time(tmp_path: Path) -> None:
    held = only_one(tmp_path / "up.lock")
    assert held and only_one(tmp_path / "up.lock") is None
    held.close()
    again = only_one(tmp_path / "up.lock")
    assert again
    again.close()


def test_colony_down_reaches_every_program_and_ends_it(log: EventLog, clock) -> None:
    proc = FakeProc()
    did: list[str] = []
    asked = iter([False, True])
    s = Supervisor(
        log, [Program("x", lambda: proc)], clock, None,
        lambda: next(asked), lambda: did.append("ctrl+c"),
    )  # fmt: skip
    s.run(every_s=0)
    assert did == ["ctrl+c"] and proc.poll() is not None


def test_a_program_that_printed_a_lot_gets_a_new_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(up, "MOST_BYTES", 10)
    out = tmp_path / "ollama.out"
    up.roll(out)
    for size, left in ((10, True), (11, False)):
        out.write_text("x" * size)
        up.roll(out)
        assert out.exists() == left
    assert (tmp_path / "ollama.out.1").read_text() == "x" * 11
