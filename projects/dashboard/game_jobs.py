"""Round 2 of the dashboard: make it feel like a game. Eight small, pure modules for the
worker agents: motion (easing, walk cycles, particles), progression (XP, achievements),
and live tracking (stats, a timeline, speech bubbles).

Lesson from round 1: every boundary is stated as a worked example, not only in words.

    python projects/dashboard/game_jobs.py > game-jobs.json
    uv run colony submit game-jobs.json
"""

from __future__ import annotations

import json

EASING = {
    "name": "game easing",
    "module": "easing",
    "spec": """\
Animation curves. Every function first clamps t into [0, 1] (t < 0 counts as 0, t > 1 as 1).

def lerp(a: float, b: float, t: float) -> float
    a + (b - a) * t.  Examples: lerp(10, 20, 0.25) == 12.5; lerp(10, 20, 2) == 20.

def smooth(t: float) -> float
    Smoothstep: 3*t**2 - 2*t**3.  Examples: smooth(0) == 0, smooth(0.5) == 0.5, smooth(1) == 1,
    smooth(-3) == 0.

def hop(t: float) -> float
    A jump arc: 4 * t * (1 - t).  Examples: hop(0.5) == 1, hop(0) == 0, hop(1) == 0,
    hop(0.25) == 0.75, hop(5) == 0.""",
    "tests": """\
import pytest
from easing import hop, lerp, smooth

def test_lerp():
    assert lerp(10, 20, 0.25) == pytest.approx(12.5)
    assert lerp(10, 20, 2) == pytest.approx(20)
    assert lerp(10, 20, -1) == pytest.approx(10)
    assert lerp(5, -5, 0.5) == pytest.approx(0)

@pytest.mark.parametrize("t,want", [(-3, 0), (0, 0), (0.25, 0.15625), (0.5, 0.5), (1, 1), (9, 1)])
def test_smooth(t, want):
    assert smooth(t) == pytest.approx(want)

@pytest.mark.parametrize("t,want", [(-1, 0), (0, 0), (0.25, 0.75), (0.5, 1), (1, 0), (5, 0)])
def test_hop(t, want):
    assert hop(t) == pytest.approx(want)
""",
}

WALK = {
    "name": "game walk cycle",
    "module": "walk",
    "spec": """\
Animation frames for pixel sprites. A sprite is a list of equal-length strings; "." is a
transparent pixel. Never modify the input list.

def lift(rows: list[str], side: str) -> list[str]
    A copy where, in the LAST row only, every non-"." pixel in one half becomes ".".
    side "left" means columns x < width // 2; side "right" means x >= width // 2.
    Any other side raises ValueError.
    Example: lift(["ab", "cd"], "left") == ["ab", ".d"];
             lift(["ab", "cd"], "right") == ["ab", "c."];
             with width 5, "left" clears x = 0, 1 and "right" clears x = 2, 3, 4.

def bob(rows: list[str]) -> list[str]
    Everything moves up one row: drop the first row and add a row of "." at the bottom.
    Example: bob(["ab", "cd"]) == ["cd", ".."]. bob([]) == [].

def walk_frames(rows: list[str]) -> list[list[str]]
    Four frames: [rows, lift(rows, "right"), rows, lift(rows, "left")].

def idle_frames(rows: list[str]) -> list[list[str]]
    Two frames: [rows, bob(rows)].""",
    "tests": """\
import pytest
from walk import bob, idle_frames, lift, walk_frames

def test_lift_examples():
    assert lift(["ab", "cd"], "left") == ["ab", ".d"]
    assert lift(["ab", "cd"], "right") == ["ab", "c."]

def test_lift_odd_width_and_transparent():
    rows = ["xxxxx", "a.bcd"]
    assert lift(rows, "left") == ["xxxxx", "..bcd"]
    assert lift(rows, "right") == ["xxxxx", "a...."]

def test_lift_bad_side_and_no_mutation():
    rows = ["ab", "cd"]
    with pytest.raises(ValueError):
        lift(rows, "up")
    lift(rows, "left")
    assert rows == ["ab", "cd"]

def test_bob():
    assert bob(["ab", "cd"]) == ["cd", ".."]
    assert bob(["abc"]) == ["..."]
    assert bob([]) == []

def test_frames():
    rows = ["ab", "cd"]
    assert walk_frames(rows) == [rows, ["ab", "c."], rows, ["ab", ".d"]]
    assert idle_frames(rows) == [rows, ["cd", ".."]]
""",
}

PARTICLES = {
    "name": "game particles",
    "module": "particles",
    "spec": """\
Particle bursts for effects (confetti when a job is done, smoke when one fails).
Deterministic: the same arguments always give the same result.

def burst(n: int, seed: int, t: float, origin: tuple[float, float] = (0.0, 0.0),
          speed: float = 60.0, gravity: float = 120.0) -> list[tuple[float, float]]
    Positions of n particles, t seconds after the burst. t < 0 or n <= 0 gives [].
    Random numbers come from this generator: state starts at seed; for each particle i in
    order 0..n-1, first update state = (state * 1103515245 + 12345) % 2147483648, then
    u = state / 2147483648.
    Particle i moves at angle a = 2 * math.pi * i / n with speed s = speed * (0.5 + 0.5 * u):
        x = origin[0] + math.cos(a) * s * t
        y = origin[1] + math.sin(a) * s * t + 0.5 * gravity * t * t
    Example: burst(1, 0, 1.0) == [(36.1688..., 60.0)] because state becomes 12345 and
    u = 12345 / 2147483648, so s = 60 * (0.5 + 0.5 * u).

def fade(t: float, life: float) -> float
    Opacity: 1 - t / life, clamped into [0, 1]. Examples: fade(0, 2) == 1, fade(1, 2) == 0.5,
    fade(3, 2) == 0, fade(-1, 2) == 1. life <= 0 gives 0.""",
    "tests": """\
import math
import pytest
from particles import burst, fade

def flat(points):
    return [c for p in points for c in p]

def test_example():
    (x, y), = burst(1, 0, 1.0)
    s = 60 * (0.5 + 0.5 * 12345 / 2147483648)
    assert x == pytest.approx(s) and y == pytest.approx(60.0)

def test_generator_and_angles():
    pts = burst(4, 7, 0.5, origin=(10.0, 20.0), speed=100.0, gravity=0.0)
    state, want = 7, []
    for i in range(4):
        state = (state * 1103515245 + 12345) % 2147483648
        s = 100.0 * (0.5 + 0.5 * state / 2147483648)
        a = 2 * math.pi * i / 4
        want.append((10.0 + math.cos(a) * s * 0.5, 20.0 + math.sin(a) * s * 0.5))
    assert flat(pts) == pytest.approx(flat(want))

def test_deterministic_and_edges():
    assert burst(5, 3, 0.7) == burst(5, 3, 0.7)
    assert burst(5, 3, 0.7) != burst(5, 4, 0.7)
    assert burst(3, 1, -0.1) == [] and burst(0, 1, 1.0) == []
    assert flat(burst(3, 1, 0.0)) == pytest.approx([0.0] * 6)

@pytest.mark.parametrize("t,life,want", [(0, 2, 1), (1, 2, 0.5), (3, 2, 0), (-1, 2, 1), (1, 0, 0)])
def test_fade(t, life, want):
    assert fade(t, life) == pytest.approx(want)
""",
}

XP = {
    "name": "game xp",
    "module": "xp",
    "spec": """\
Experience points and levels, earned from log events (dicts).

def xp_for(event: dict) -> int
    event["event"] == "worker.finished" and event.get("stage") == "done"     -> 100
    event["event"] == "test.run" and event.get("failed") == 0 and event.get("passed", 0) > 0
                                                                              -> 10
    event["event"] == "lint.run" and event.get("issues") == 0               -> 20
    anything else (including a missing "event" key)                           -> 0

def level(xp: int) -> int
    Level L starts at 50 * L * (L + 1) XP. Return the highest L whose start is <= xp.
    Examples: 0 -> 0, 99 -> 0, 100 -> 1, 299 -> 1, 300 -> 2, 599 -> 2, 600 -> 3. Negative -> 0.

def progress(xp: int) -> float
    How far xp is from the start of its level to the start of the next, from 0.0 up to (not
    including) 1.0. Examples: 0 -> 0.0, 50 -> 0.5, 100 -> 0.0, 200 -> 0.5, 450 -> 0.5.

def tally(events: list[dict], key: str) -> dict[str, int]
    Total xp_for per value of event[key], for events where event.get(key) is a non-empty
    string. Values whose total is 0 are still included if they appear.""",
    "tests": """\
import pytest
from xp import level, progress, tally, xp_for

@pytest.mark.parametrize("event,want", [
    ({"event": "worker.finished", "stage": "done"}, 100),
    ({"event": "worker.finished", "stage": "failed"}, 0),
    ({"event": "test.run", "passed": 3, "failed": 0}, 10),
    ({"event": "test.run", "passed": 3, "failed": 1}, 0),
    ({"event": "test.run", "passed": 0, "failed": 0}, 0),
    ({"event": "lint.run", "issues": 0}, 20),
    ({"event": "lint.run", "issues": 2}, 0),
    ({"event": "model.call"}, 0),
    ({}, 0),
])
def test_xp_for(event, want):
    assert xp_for(event) == want

@pytest.mark.parametrize("xp,want", [(-5, 0), (0, 0), (99, 0), (100, 1), (299, 1), (300, 2),
                                     (599, 2), (600, 3), (5499, 9), (5500, 10)])
def test_level(xp, want):
    assert level(xp) == want

@pytest.mark.parametrize("xp,want", [(0, 0.0), (50, 0.5), (100, 0.0), (200, 0.5), (450, 0.5),
                                     (299, 0.995)])
def test_progress(xp, want):
    assert progress(xp) == pytest.approx(want)

def test_tally():
    events = [
        {"event": "worker.finished", "stage": "done", "worker": "w1"},
        {"event": "test.run", "passed": 2, "failed": 0, "worker": "w1"},
        {"event": "test.run", "passed": 2, "failed": 1, "worker": "w2"},
        {"event": "lint.run", "issues": 0, "worker": "w2"},
        {"event": "lint.run", "issues": 0, "worker": ""},
        {"event": "lint.run", "issues": 0},
        {"event": "model.call", "worker": "w3"},
    ]
    assert tally(events, "worker") == {"w1": 110, "w2": 20, "w3": 0}
""",
}

STATS = {
    "name": "game stats",
    "module": "stats",
    "spec": """\
Live counters per agent (or per worker), from log events (dicts).

def stats(events: list[dict], key: str = "agent") -> dict[str, dict[str, int]]
    For every event where event.get(key) is a non-empty string, that value gets an entry
    {"calls": 0, "tokens": 0, "model_ms": 0, "tests": 0, "done": 0, "failed": 0}, then:
      "model.call"       -> calls += 1, tokens += event.get("tokens_out", 0),
                            model_ms += event.get("latency_ms", 0)
      "test.run"         -> tests += 1
      "worker.finished"  -> done += 1 if event.get("stage") == "done";
                            failed += 1 if event.get("stage") == "failed"
    Other events only create the entry. Events without an "event" key are skipped.""",
    "tests": """\
from stats import stats

ZERO = {"calls": 0, "tokens": 0, "model_ms": 0, "tests": 0, "done": 0, "failed": 0}

def test_counts():
    events = [
        {"event": "model.call", "agent": "executor", "tokens_out": 100, "latency_ms": 900},
        {"event": "model.call", "agent": "executor", "tokens_out": 50},
        {"event": "test.run", "agent": "tester"},
        {"event": "worker.finished", "agent": "manager", "stage": "done"},
        {"event": "worker.finished", "agent": "manager", "stage": "failed"},
        {"event": "worker.finished", "agent": "manager", "stage": "blocked"},
        {"event": "gpu.yield", "agent": "efficiency"},
        {"event": "model.call", "agent": None, "tokens_out": 999},
        {"event": "model.call", "agent": "", "tokens_out": 999},
        {"agent": "ghost"},
    ]
    assert stats(events) == {
        "executor": {**ZERO, "calls": 2, "tokens": 150, "model_ms": 900},
        "tester": {**ZERO, "tests": 1},
        "manager": {**ZERO, "done": 1, "failed": 1},
        "efficiency": dict(ZERO),
    }

def test_other_key_and_empty():
    events = [{"event": "model.call", "worker": "w1", "tokens_out": 5, "latency_ms": 7}]
    assert stats(events, key="worker") == {"w1": {**ZERO, "calls": 1, "tokens": 5, "model_ms": 7}}
    assert stats([]) == {}
""",
}

ACHIEVEMENTS = {
    "name": "game achievements",
    "module": "achievements",
    "spec": """\
Achievements unlocked by log events (dicts), processed in list order.

def unlocked(events: list[dict]) -> list[str]
    Return achievement names in the order they were first unlocked; each name at most once.
      "first-job":  the first "worker.finished" event with stage "done"
      "clean-code": the first "lint.run" event with issues == 0
      "comeback":   the first "worker.finished" with stage "done" and attempts >= 2
      "big-brain":  the first "model.call" with model "qwen3:14b"
      "game-on":    the first "gpu.yield"
      "streak-5":   the fifth "worker.finished" with stage "done" in a row; a
                    "worker.finished" with any other stage resets the count to 0
    One event can unlock several achievements; list them in the order above.
    Events without an "event" key are skipped.""",
    "tests": """\
from achievements import unlocked

def done(attempts=1):
    return {"event": "worker.finished", "stage": "done", "attempts": attempts}

def test_empty_and_basic():
    assert unlocked([]) == []
    assert unlocked([done()]) == ["first-job"]

def test_one_event_unlocks_two_in_order():
    assert unlocked([done(attempts=2)]) == ["first-job", "comeback"]

def test_each_once_in_unlock_order():
    events = [
        {"event": "gpu.yield"},
        {"event": "model.call", "model": "qwen3:8b"},
        {"event": "model.call", "model": "qwen3:14b"},
        {"event": "lint.run", "issues": 3},
        {"event": "lint.run", "issues": 0},
        done(), done(), {"event": "gpu.yield"}, {"event": "lint.run", "issues": 0},
        {},
    ]
    assert unlocked(events) == ["game-on", "big-brain", "clean-code", "first-job"]

def test_streak_resets():
    fail = {"event": "worker.finished", "stage": "failed"}
    assert "streak-5" not in unlocked([done()] * 4 + [fail] + [done()] * 4)
    assert unlocked([done()] * 4 + [fail] + [done()] * 5)[-1] == "streak-5"
    assert unlocked([done()] * 5) == ["first-job", "streak-5"]
""",
}

TIMELINE = {
    "name": "game timeline",
    "module": "timeline",
    "spec": """\
An activity timeline for the HUD.

def buckets(timestamps: list[float], now: float, width_s: float = 60.0,
            count: int = 30) -> list[int]
    Count timestamps into `count` buckets of `width_s` seconds; the last bucket is the most
    recent. For each ts: age = now - ts. Skip it if age < 0 or age >= width_s * count.
    Otherwise it goes in bucket index count - 1 - int(age // width_s).
    Examples with now=100, width_s=10, count=3: ts 100 -> index 2; ts 90.5 -> index 2;
    ts 90 -> index 1; ts 71 -> index 0; ts 70 -> skipped; ts 101 -> skipped.

def sparkline(counts: list[int]) -> str
    One character per count from " ▁▂▃▄▅▆▇█" (a space, then U+2581..U+2588): the character
    at index round(c / max(counts) * 8). If counts is empty, return "". If every count is 0,
    return spaces. Example: sparkline([0, 1, 2, 4]) == " ▂▄█".""",
    "tests": """\
from timeline import buckets, sparkline

def test_bucket_examples():
    assert buckets([100, 90.5, 90, 71, 70, 101], now=100, width_s=10, count=3) == [1, 1, 2]

def test_defaults_and_empty():
    assert buckets([], now=5.0) == [0] * 30
    assert buckets([0.0], now=0.0) == [0] * 29 + [1]
    assert buckets([0.0], now=1799.9)[0] == 1
    assert buckets([0.0], now=1800.0) == [0] * 30

def test_sparkline():
    assert sparkline([0, 1, 2, 4]) == " \\u2582\\u2584\\u2588"
    assert sparkline([3, 3]) == "\\u2588\\u2588"
    assert sparkline([0, 0, 0]) == "   "
    assert sparkline([]) == ""
    assert sparkline([1, 8]) == "\\u2581\\u2588"
""",
}

BUBBLE = {
    "name": "game speech bubble",
    "module": "bubble",
    "spec": """\
def wrap(text: str, width: int, max_lines: int) -> list[str]
    Greedy word wrap for speech bubbles. Split text on whitespace into words. Fill each line
    with as many words as fit, joined by single spaces, without going over width characters.
    A word longer than width is split into pieces of width characters (the last piece may be
    shorter), and each piece is treated as a word.
    If that gives more than max_lines lines, keep the first max_lines lines and replace the
    last kept line with its first width - 3 characters followed by "..." (strip any trailing
    space before adding "...").
    Empty or whitespace-only text gives [].
    Examples:
      wrap("the quick brown fox", 10, 3) == ["the quick", "brown fox"]
      wrap("abcdefghij", 4, 5) == ["abcd", "efgh", "ij"]
      wrap("one two three four five", 9, 2) == ["one two", "three..."]
      wrap("aa bb", 2, 1) == ["..."]  (width - 3 is negative: keep no characters)""",
    "tests": """\
from bubble import wrap

def test_examples():
    assert wrap("the quick brown fox", 10, 3) == ["the quick", "brown fox"]
    assert wrap("abcdefghij", 4, 5) == ["abcd", "efgh", "ij"]
    assert wrap("one two three four five", 9, 2) == ["one two", "three..."]
    assert wrap("aa bb", 2, 1) == ["..."]

def test_spacing_and_empty():
    assert wrap("  hello   world  ", 20, 2) == ["hello world"]
    assert wrap("", 10, 2) == [] and wrap("   ", 10, 2) == []

def test_exact_fit():
    assert wrap("abc def", 7, 1) == ["abc def"]
    assert wrap("abc defg", 7, 2) == ["abc", "defg"]

def test_cut_strips_trailing_space():
    assert wrap("ab cd efghij", 6, 1) == ["ab..."]
""",
}

JOBS = [EASING, WALK, PARTICLES, XP, STATS, ACHIEVEMENTS, TIMELINE, BUBBLE]

if __name__ == "__main__":
    print(json.dumps(JOBS, indent=2))
