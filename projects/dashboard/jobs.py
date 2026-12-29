"""The dashboard's jobs: five small, pure modules the worker agents write and prove.

Each job is one stdlib-only module with exact acceptance tests. The system tier writes the
page and the glue (src/colony/dashboard/) and adopts these modules after review.

    python projects/dashboard/jobs.py > dashboard-jobs.json
    uv run colony submit dashboard-jobs.json
"""

from __future__ import annotations

import json

BOARD = {
    "name": "dashboard board",
    "module": "board",
    "spec": """\
def fold(events: list[dict], now: float, idle_s: float = 20.0) -> dict

Fold a list of log events (dicts) into the dashboard's state. Return
{"agents": {...}, "jobs": {...}, "paused": bool}. Process events in list order.

agents: for each event whose "agent" is a non-empty string and whose "ts" is a number, set
agents[agent] = {"activity": ACTIVITY.get(event["event"], "working"), "since": event["ts"]}.
After all events, an agent whose "since" is older than now - idle_s gets activity "idle"
("since" unchanged).

ACTIVITY = {"model.call": "thinking", "test.run": "testing", "worker.asked": "asking",
"manager.answered": "answering", "manager.escalated": "asking you",
"manager.triage": "triaging", "policy.refused": "refusing", "sandbox.rejected": "rejected",
"gpu.yield": "pausing", "gpu.resume": "working"}

jobs: keyed by the event's "task_id".
  "job.submitted" -> jobs[task_id] = {"name": event["job"], "stage": "queued"}
  "worker.claimed" -> stage "working", only if task_id is already in jobs
  "worker.finished" -> stage = event["stage"], only if task_id is already in jobs

paused: "gpu.yield" sets it True, "gpu.resume" sets it False. Starts False.
Events without an "event" key are skipped. Do not modify the input.""",
    "tests": """\
import copy
from board import fold

def ev(event, ts, agent=None, **kw):
    return {"event": event, "ts": ts, "agent": agent, **kw}

def test_empty():
    assert fold([], now=100.0) == {"agents": {}, "jobs": {}, "paused": False}

def test_agent_activity_and_default():
    out = fold([ev("model.call", 95.0, "executor"), ev("worker.claimed", 96.0, "manager")],
               now=100.0)
    assert out["agents"] == {"executor": {"activity": "thinking", "since": 95.0},
                             "manager": {"activity": "working", "since": 96.0}}

def test_latest_event_wins_and_idle():
    out = fold([ev("model.call", 10.0, "executor"), ev("test.run", 50.0, "tester"),
                ev("manager.escalated", 90.0, "manager")], now=100.0)
    assert out["agents"]["executor"] == {"activity": "idle", "since": 10.0}
    assert out["agents"]["tester"] == {"activity": "idle", "since": 50.0}
    assert out["agents"]["manager"] == {"activity": "asking you", "since": 90.0}
    out = fold([ev("model.call", 10.0, "executor"), ev("test.run", 11.0, "executor")],
               now=20.0, idle_s=30.0)
    assert out["agents"]["executor"] == {"activity": "testing", "since": 11.0}

def test_skips_bad_agents_and_events():
    out = fold([ev("model.call", 1.0, None), ev("model.call", 1.0, ""),
                ev("model.call", None, "executor"), {"ts": 2.0, "agent": "tester"}], now=2.0)
    assert out["agents"] == {}

def test_jobs_lifecycle():
    out = fold([ev("job.submitted", 1.0, task_id="a", job="fizzbuzz"),
                ev("job.submitted", 1.0, task_id="b", job="rle"),
                ev("worker.claimed", 2.0, "manager", task_id="a"),
                ev("worker.finished", 3.0, task_id="a", stage="done"),
                ev("worker.claimed", 4.0, "manager", task_id="b"),
                ev("worker.claimed", 4.0, "manager", task_id="zzz"),
                ev("worker.finished", 5.0, task_id="zzz", stage="failed")], now=5.0)
    assert out["jobs"] == {"a": {"name": "fizzbuzz", "stage": "done"},
                           "b": {"name": "rle", "stage": "working"}}

def test_paused():
    assert fold([ev("gpu.yield", 1.0, "efficiency")], now=1.0)["paused"] is True
    out = fold([ev("gpu.yield", 1.0, "efficiency"), ev("gpu.resume", 2.0, "efficiency")],
               now=2.0)
    assert out["paused"] is False
    assert out["agents"]["efficiency"]["activity"] == "working"

def test_input_untouched():
    events = [ev("job.submitted", 1.0, task_id="a", job="x"), ev("model.call", 1.0, "executor")]
    before = copy.deepcopy(events)
    fold(events, now=100.0)
    assert events == before
""",
}

STATIONS = {
    "name": "dashboard stations",
    "module": "stations",
    "spec": """\
def goal(agent: str, activity: str, paused: bool = False) -> str

Pick the station an agent walks to. Check these rules in order, first match wins:
1. paused is True -> "breakroom" (everyone rests while a game has the GPU)
2. activity "testing" -> "test_bench"
3. activity "thinking" and agent "executor" -> "workbench"
4. activity "asking" -> "desk_manager"
5. activity "asking you" -> "inbox"
6. anything else (including "idle") -> "desk_" + agent""",
    "tests": """\
import pytest
from stations import goal

@pytest.mark.parametrize("agent,activity,want", [
    ("tester", "testing", "test_bench"),
    ("executor", "thinking", "workbench"),
    ("manager", "thinking", "desk_manager"),
    ("executor", "asking", "desk_manager"),
    ("manager", "asking you", "inbox"),
    ("executor", "idle", "desk_executor"),
    ("log_reviewer", "working", "desk_log_reviewer"),
    ("efficiency", "pausing", "desk_efficiency"),
])
def test_rules(agent, activity, want):
    assert goal(agent, activity) == want

def test_paused_beats_everything():
    for activity in ["testing", "thinking", "asking", "asking you", "idle"]:
        assert goal("executor", activity, paused=True) == "breakroom"
    assert goal("tester", "testing", paused=False) == "test_bench"
""",
}

ROUTE = {
    "name": "dashboard route",
    "module": "route",
    "spec": """\
def route(grid: list[str], start: tuple[int, int], goal: tuple[int, int]) -> list[tuple[int, int]]

Shortest walk on a tile grid, found by breadth-first search. Positions are (x, y) and the
tile at (x, y) is grid[y][x]. "#" is a wall; every other character can be walked on. Moves go
one tile up, down, left or right (no diagonals). Return the path as a list of (x, y) tuples
from start to goal, both included. start == goal gives [start]. Return [] if there is no path,
or if start or goal is outside the grid or on a wall. All rows have the same length.""",
    "tests": """\
from route import route

GRID = [
    "#######",
    "#..#..#",
    "#..#..#",
    "#.....#",
    "#######",
]

def check(path, grid, start, goal, length):
    assert path[0] == start and path[-1] == goal
    assert len(path) == length
    for (x0, y0), (x1, y1) in zip(path, path[1:]):
        assert abs(x0 - x1) + abs(y0 - y1) == 1
    for x, y in path:
        assert grid[y][x] != "#"
    assert all(isinstance(p, tuple) for p in path)

def test_around_the_wall():
    p = route(GRID, (1, 1), (5, 1))
    check(p, GRID, (1, 1), (5, 1), 9)

def test_straight_line():
    p = route(GRID, (1, 3), (5, 3))
    assert p == [(1, 3), (2, 3), (3, 3), (4, 3), (5, 3)]

def test_same_tile():
    assert route(GRID, (2, 2), (2, 2)) == [(2, 2)]

def test_blocked_and_bad_input():
    walled = ["#####", "#.#.#", "#####"]
    assert route(walled, (1, 1), (3, 1)) == []
    assert route(GRID, (0, 0), (1, 1)) == []
    assert route(GRID, (1, 1), (9, 9)) == []
    assert route(GRID, (-1, 1), (1, 1)) == []

def test_open_floor_is_shortest():
    grid = ["." * 30] * 20
    p = route(grid, (0, 0), (29, 19))
    check(p, grid, (0, 0), (29, 19), 49)
""",
}

FEED = {
    "name": "dashboard feed",
    "module": "feed",
    "spec": """\
def ago(seconds: float) -> str
Under 5 seconds (or negative) -> "just now". Under 60 -> f"{int(seconds)}s ago".
Under 3600 -> f"{int(seconds // 60)}m ago". Otherwise f"{int(seconds // 3600)}h ago".

def line(event: dict, now: float, names: dict[str, str]) -> str | None
One human-readable line for the activity feed, or None for events it doesn't describe.
names maps a task_id to a job name; a missing task_id gives the name "a job".
The text depends on event["event"] (fields come from the event dict):
  "job.submitted"     -> f"{job} queued"            (job = event["job"])
  "worker.claimed"    -> f"manager picked up {name}"
  "model.call"        -> f"{agent} is thinking"
  "test.run"          -> f"tester: {passed} passed, {failed} failed"
  "worker.asked"      -> f"{agent} asked: {question}"  (question longer than 60 characters is
                         cut to its first 60 characters followed by "...")
  "manager.answered"  -> f"manager answered ({via})"
  "manager.escalated" -> f"manager is asking you ({why})"
  "worker.finished"   -> f"{name} {stage}"
  "gpu.yield"         -> f"pausing: {top} is using the GPU"  (top None -> "a game")
  "gpu.resume"        -> "GPU is free, back to work"
Return f"{ago(now - event['ts'])} · {text}" (a space, a middle dot U+00B7, a space).""",
    "tests": """\
import pytest
from feed import ago, line

@pytest.mark.parametrize("s,want", [(-3, "just now"), (0, "just now"), (4.9, "just now"),
    (5, "5s ago"), (59.9, "59s ago"), (60, "1m ago"), (3599, "59m ago"), (3600, "1h ago"),
    (7300, "2h ago")])
def test_ago(s, want):
    assert ago(s) == want

NAMES = {"t1": "fizzbuzz"}

@pytest.mark.parametrize("event,want", [
    ({"event": "job.submitted", "ts": 100, "job": "rle"}, "rle queued"),
    ({"event": "worker.claimed", "ts": 100, "task_id": "t1"}, "manager picked up fizzbuzz"),
    ({"event": "worker.claimed", "ts": 100, "task_id": "nope"}, "manager picked up a job"),
    ({"event": "model.call", "ts": 100, "agent": "executor"}, "executor is thinking"),
    ({"event": "test.run", "ts": 100, "passed": 3, "failed": 1}, "tester: 3 passed, 1 failed"),
    ({"event": "worker.asked", "ts": 100, "agent": "executor", "question": "Tabs?"},
     "executor asked: Tabs?"),
    ({"event": "manager.answered", "ts": 100, "via": "local"}, "manager answered (local)"),
    ({"event": "manager.escalated", "ts": 100, "why": "a matter of preference"},
     "manager is asking you (a matter of preference)"),
    ({"event": "worker.finished", "ts": 100, "task_id": "t1", "stage": "done"}, "fizzbuzz done"),
    ({"event": "gpu.yield", "ts": 100, "top": "game.exe"}, "pausing: game.exe is using the GPU"),
    ({"event": "gpu.yield", "ts": 100, "top": None}, "pausing: a game is using the GPU"),
    ({"event": "gpu.resume", "ts": 100}, "GPU is free, back to work"),
])
def test_lines(event, want):
    assert line(event, 100.0, NAMES) == "just now \\u00b7 " + want

def test_age_prefix_and_unknown():
    e = {"event": "gpu.resume", "ts": 40.0}
    assert line(e, 100.0, {}) == "1m ago \\u00b7 GPU is free, back to work"
    assert line({"event": "health.tick", "ts": 1.0}, 2.0, {}) is None

def test_long_question_is_cut():
    q = "x" * 61
    got = line({"event": "worker.asked", "ts": 1.0, "agent": "executor", "question": q},
               1.0, {})
    assert got == "just now \\u00b7 executor asked: " + "x" * 60 + "..."
    q = "y" * 60
    got = line({"event": "worker.asked", "ts": 1.0, "agent": "executor", "question": q},
               1.0, {})
    assert got.endswith("asked: " + "y" * 60)
""",
}

SPRITE = {
    "name": "dashboard sprite",
    "module": "sprite",
    "spec": """\
Pixel-art helpers. A sprite is a list of equal-length strings; "." is a transparent pixel and
every other character is a palette key.

def pixels(rows: list[str], palette: dict[str, str]) -> list[tuple[int, int, str]]
Return (x, y, color) for every non-"." pixel, row by row from the top, left to right within a
row. Raise ValueError if a character other than "." is missing from palette.

def mirror(rows: list[str]) -> list[str]
The sprite flipped left-to-right (each row reversed).

def outline(rows: list[str], ink: str) -> list[str]
Add a one-pixel border: first pad the sprite with one "." on every side (the result is 2
wider and 2 taller), then turn every "." that touches a non-"." pixel up, down, left or right
(not diagonally) into ink. Check neighbours in the padded sprite before any change.
Pixels that were already non-"." stay as they are.""",
    "tests": """\
import pytest
from sprite import mirror, outline, pixels

def test_pixels_order_and_transparency():
    rows = ["a.", ".b"]
    assert pixels(rows, {"a": "#f00", "b": "#00f"}) == [(0, 0, "#f00"), (1, 1, "#00f")]
    assert pixels(["..", ".."], {}) == []

def test_pixels_unknown_key():
    with pytest.raises(ValueError):
        pixels(["ax"], {"a": "#fff"})

def test_mirror():
    assert mirror(["ab.", ".cd"]) == [".ba", "dc."]
    assert mirror([]) == []

def test_outline_single_pixel():
    assert outline(["a"], "k") == [".k.", "kak", ".k."]

def test_outline_shape():
    assert outline(["aa", "a."], "k") == [
        ".kk.",
        "kaak",
        "kak.",
        ".k..",
    ]
""",
}

JOBS = [BOARD, STATIONS, ROUTE, FEED, SPRITE]

if __name__ == "__main__":
    print(json.dumps(JOBS, indent=2))
