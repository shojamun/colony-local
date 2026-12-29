from __future__ import annotations

import subprocess
import sys
import threading
import time
from itertools import pairwise
from pathlib import Path

from colony.efficiency import Efficiency
from colony.logs import EventLog, _cross_process_lock, read_events, read_since
from colony.quality import Quality
from colony.squad import SquadLeads
from colony.store import Store


def test_bind_adds_fields_to_every_event(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "e.jsonl")
    w = log.bind(worker="w1")
    w.emit("model.call", agent="executor")
    w.bind(job="x").emit("test.run")
    log.emit("plain")
    events, _ = read_events(log.path)
    assert [e.get("worker") for e in events] == ["w1", "w1", None]
    assert events[1]["job"] == "x"
    assert w.path == log.path


_WRITER = """
import sys
from colony.logs import EventLog
log = EventLog(sys.argv[1]).bind(worker=sys.argv[2])
for i in range(int(sys.argv[3])):
    log.emit("model.call", agent="executor", n=i, pad="x" * 300)
"""


def test_processes_writing_at_once_never_break_lines(tmp_path: Path) -> None:
    # Several workers and the control plane append to one log. Interleaved writes would turn
    # into log.malformed events and lost data.
    path = tmp_path / "e.jsonl"
    procs = [
        subprocess.Popen([sys.executable, "-c", _WRITER, str(path), f"w{k}", "400"])
        for k in range(4)
    ]
    for p in procs:
        assert p.wait(timeout=60) == 0
    events, _ = read_events(path)
    assert not [e for e in events if e["event"] == "log.malformed"]
    assert len(events) == 1600
    times = [e["ts"] for e in events]
    # the clock itself may step back a little between processors: 15 microseconds, on GitHub
    assert all(b > a - 0.001 for a, b in pairwise(times))


def test_a_busy_log_holds_nobody_up(tmp_path: Path) -> None:
    """Windows' own way to wait for a file tries once a second, and an agent stood still for it."""
    log = EventLog(tmp_path / "e.jsonl")
    held = threading.Event()

    def hold() -> None:
        with _cross_process_lock(log.path):
            held.set()
            time.sleep(0.1)

    other = threading.Thread(target=hold)
    other.start()
    held.wait()
    began = time.monotonic()
    log.emit("x")
    other.join()
    assert time.monotonic() - began < 0.6


def test_a_damaged_line_stops_nobody(tmp_path: Path) -> None:
    """A power cut can leave one. It had no time, and four agents crashed on every look at it."""
    log = EventLog(tmp_path / "e.jsonl", lambda: 100.0)
    log.emit("a")
    with log.path.open("a") as f:
        f.write('{"ts": 17, bro\n{"ts": null, "event": "x"}\n')
    log.emit("b")
    got = read_since(log.path, 50.0)
    assert [e["event"] for e in got] == ["a", "log.malformed", "log.malformed", "b"]
    store = Store(":memory:", lambda: 100.0)
    for agent in (Efficiency(store, log), Quality(store, log), SquadLeads(store, log)):
        agent.tick(100.0)
