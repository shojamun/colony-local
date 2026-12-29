"""Builds the dashboard scene from the event log: the floor, the agents, the jobs, the feed,
and the game layer (levels, achievements, live stats).

The logic modules next to this one were written and proven by Colony's worker agents:
board, stations, route, feed, sprite (round 1) and easing, walk, particles, xp, stats,
achievements, timeline, bubble (round 2). See docs/reports/. This file is glue.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from colony import squad
from colony.dashboard.achievements import unlocked
from colony.dashboard.board import fold
from colony.dashboard.bubble import wrap
from colony.dashboard.easing import hop, smooth
from colony.dashboard.feed import line
from colony.dashboard.particles import burst, fade
from colony.dashboard.route import route
from colony.dashboard.stations import goal
from colony.dashboard.stats import stats
from colony.dashboard.timeline import buckets, sparkline
from colony.dashboard.wardrobe import LOOKS, figure
from colony.dashboard.xp import level, progress, tally
from colony.floor.layout import BENCHES, FEED_LINES, STAFF, TEAM
from colony.floor.world import GRID, ROOMS, STATIONS
from colony.logs import Event, read_events
from colony.logs import tail_events as tail_events
from colony.people import called

TEAM_COLORS = ["#3b3b4f", "#8f2d56", "#2d6a4f", "#6a4c93"]  # worker 1, 2, 3, 4+


@lru_cache(maxsize=512)
def _route(start: tuple[int, int], end: tuple[int, int]) -> tuple[tuple[int, int], ...]:
    return tuple(route(GRID, start, end))


# --- static assets: sent once per page load ------------------------------------------------

FPS = 30
EFFECT_S = 1.2
LONGEST_S = 180.0  # a model call that takes longer has probably died


def _effect(n: int, seed: int, speed: float, gravity: float) -> list[list[list[float]]]:
    """Particle positions and opacity per frame: [[x, y, alpha], ...] for each frame."""
    out = []
    for f in range(int(EFFECT_S * FPS)):
        t = f / FPS
        a = round(fade(t, EFFECT_S), 3)
        pts = burst(n, seed, t, speed=speed, gravity=gravity)
        out.append([[round(x, 1), round(y, 1), a] for x, y in pts])
    return out


def assets() -> dict[str, Any]:
    samples = [i / 32 for i in range(33)]
    return {
        "sprites": {name: figure(look) for name, look in LOOKS.items()},
        "team_colors": TEAM_COLORS,
        "curves": {
            "smooth": [round(smooth(t), 4) for t in samples],
            "hop": [round(hop(t), 4) for t in samples],
        },
        "fps": FPS,
        "effects": {
            "done": _effect(24, 7, speed=70.0, gravity=140.0),
            "failed": _effect(14, 3, speed=22.0, gravity=-30.0),
        },
    }


sprites = assets  # older name


# --- the scene -------------------------------------------------------------------------------


def _bench(team: int) -> int:
    return (team - 1) % BENCHES + 1


def _rename(events: list[Event], teams: dict[str, int]) -> list[Event]:
    """Executor and tester events become executor-1, tester-2, ... by worker. Those of
    workers no longer on the floor keep their plain name, which no one on the floor has.
    Work on a request belongs to no worker: the first squad shows it."""
    first = min(teams.values(), default=1)
    out = []
    for e in events:
        agent, k = e.get("agent"), teams.get(e.get("worker") or "")
        if agent == "squad_lead":
            agent = "lead"
        if agent in TEAM and "worker" not in e and e.get("request_id"):
            k = first
        if agent in TEAM and k:
            e = {**e, "agent": f"{agent}-{k}"}
        out.append(e)
    return out


def _station(name: str, base: str, team: int, activity: str, paused: bool) -> str:
    where = goal(base, activity, paused)
    if where in ("workbench", "test_bench"):
        return f"{where}_{_bench(team)}"
    if where == f"desk_{base}":
        return f"desk_{name}"
    return where


def _position(station: str) -> tuple[int, int]:
    if station in STATIONS:
        return STATIONS[station]
    base, _, k = station.rpartition("-")  # desk_executor-5 sits at bench 2's desk
    return STATIONS[f"{base}-{_bench(int(k))}"]


def still_at_it(last: Event, over: set[str], now: float) -> bool:
    """Whether a model is answering this agent right now. `over`: requests that ended, as a
    stopped one never hears its answer. Nor does a crashed one, so not for ever."""
    return (
        last.get("event") == "model.started"
        and now - last["ts"] < LONGEST_S
        and last.get("request_id") not in over
    )


def ended(events: list[Event]) -> set[str]:
    done = ("request.answered", "request.stopped", "request.error")
    return {str(e.get("task_id")) for e in events if e.get("event") in done}


def on_the_floor(events: list[Event], now: float) -> list[Event]:
    """The events, with the agents named as on the floor."""
    return _rename(events, squad.teams(events, now))


def _say(e: Event, current_job: str | None) -> str:
    kind = e.get("event")
    if kind in ("model.call", "model.started"):
        return f"writing {current_job}" if current_job else "thinking"
    if kind == "test.run":
        return f"{e.get('passed', 0)} passed, {e.get('failed', 0)} failed"
    if kind == "lint.run":
        n = e.get("issues", 0)
        return "lint clean!" if n == 0 else f"{n} lint issues"
    if kind == "worker.asked":
        return str(e.get("question", "a question"))
    if kind == "manager.answered":
        return f"answered ({e.get('via')})"
    if kind == "manager.escalated":
        return f"asking you: {e.get('why')}"
    if kind == "manager.triage":
        return str(e.get("action", "triage")).replace("_", " ")
    if kind == "gpu.yield":
        return "game on, pausing"
    if kind == "sandbox.rejected":
        return "sandbox said no"
    if kind == "squad.update":
        return str(e.get("status", ""))
    if kind == "resolver.resolved":
        return f"fixed: {str(e.get('signature', '')).split(':')[0].replace('_', ' ')}"
    if kind == "resolver.escalated":
        return "needs a system fix"
    if kind == "efficiency.alert":
        return f"{str(e.get('rule', '')).replace('_', ' ')} {e.get('rate', 0):.0%}"
    if kind == "quality.review":
        return f"quality {e.get('score')}/10"
    if kind == "plan.standup":
        return "stand-up!"
    if kind == "report.written":
        return "report filed"
    return ""


def _held(events: list[Event]) -> bool:
    for e in reversed(events):
        if e.get("event") in ("colony.paused", "colony.resumed"):
            return bool(e["event"] == "colony.paused")
    return False


def _workers(events: list[Event], teams: dict[str, int]) -> list[dict[str, Any]]:
    """XP belongs to a worker process: a new process starts again at level 0."""
    xp = tally(events, "worker")
    return [
        {
            "team": k,
            "worker": w,
            "xp": xp.get(w, 0),
            "level": level(xp.get(w, 0)),
            "progress": round(progress(xp.get(w, 0)), 3),
        }
        for w, k in teams.items()
    ]


def scene(events: list[Event], now: float) -> dict[str, Any]:
    teams = squad.teams(events, now)
    named = _rename(events, teams)
    state = fold(named, now)
    held = _held(events)  # paused by the user, which the board doesn't know about
    paused = bool(state["paused"]) or held

    last: dict[str, Event] = {}
    job_of: dict[str, str] = {}  # worker -> job it is on
    for e in named:
        if isinstance(e.get("agent"), str) and e["agent"]:
            last[e["agent"]] = e
        if e.get("event") == "job.started" and isinstance(e.get("worker"), str):
            job_of[e["worker"]] = str(e.get("job", ""))

    roster = [(f"{r}-{k}", r, k) for k in (sorted(teams.values()) or [1]) for r in TEAM]
    roster += [(r, r, 0) for r in STAFF]
    agents = []
    over = ended(events)
    for name, base, team in roster:
        info = state["agents"].get(name, {"activity": "idle", "since": None})
        activity = info["activity"]
        if name in last and last[name]["event"] == "model.started":
            activity = "thinking" if still_at_it(last[name], over, now) else "idle"
        station = _station(name, base, team, activity, paused)
        home = _position(f"desk_{name}")
        target = _position(station)
        said = ""
        if activity != "idle" and name in last:
            said = _say(last[name], job_of.get(str(last[name].get("worker", ""))))
        agents.append(
            {
                "name": name,
                "called": called(name),
                "role": base,
                "team": team,
                "activity": activity,
                "station": station,
                "route": [list(p) for p in _route(home, target)],
                "bubble": wrap(said, 18, 2) if said and not paused else [],
                "seen": last[name]["ts"] if name in last else None,
            }
        )

    names = {tid: j["name"] for tid, j in state["jobs"].items()}
    lines: list[str] = []
    for e in reversed(named):  # newest first; stop as soon as the feed is full
        if len(lines) == FEED_LINES:
            break
        if text := _safe_line(e, now, names):
            lines.append(text)
    jobs = [{"id": tid, **j} for tid, j in state["jobs"].items()]
    counts: dict[str, int] = {}
    for j in jobs:
        counts[j["stage"]] = counts.get(j["stage"], 0) + 1

    activity = buckets([e["ts"] for e in events if isinstance(e.get("ts"), (int, float))], now)
    return {
        "grid": GRID,
        "rooms": {k: list(v) for k, v in ROOMS.items()},
        # squads past the bench count share a bench: list their desks too, so the page
        # finds every agent's station (it crashed on squad 4 of 9 after killed runs)
        "stations": {
            **{k: list(v) for k, v in STATIONS.items()},
            **{a["station"]: list(_position(a["station"])) for a in agents},
        },
        "agents": agents,
        "workers": _workers(events, teams),
        "stats": {
            f"worker {teams[w]}": v for w, v in stats(events, "worker").items() if w in teams
        },
        "achievements": unlocked(events),
        "timeline": {"counts": activity, "spark": sparkline(activity)},
        "jobs": jobs[-20:],
        "counts": counts,
        "paused": paused,
        "pause_reason": "you paused Colony"
        if held
        else "a game has the GPU"
        if state["paused"]
        else "",
        "feed": lines,
    }


def _safe_line(e: Event, now: float, names: dict[str, str]) -> str | None:
    """One bad event (a missing field, say) must not take the feed down."""
    try:
        text = line(e, now, names)
    except (KeyError, TypeError, ValueError):
        return None
    return text and _by_name(text, str(e.get("agent") or ""))


def _by_name(text: str, agent: str) -> str:
    """ "5m ago \u00b7 executor-2 is thinking" -> "5m ago \u00b7 Cedar is thinking"."""
    when, dot, said = text.partition(" \u00b7 ")
    first, space, rest = said.partition(" ")
    role = first.rstrip(":")
    name = called(agent if agent.partition("-")[0] == role else role)
    if not name:  # it starts with a job or a game, not with one of them
        return text
    return f"{when}{dot}{name}{first[len(role) :]}{space}{rest}"


# --- live updates ----------------------------------------------------------------------------


async def stream(
    path: Path,
    clock: Callable[[], float],
    disconnected: Callable[[], Awaitable[bool]],
    poll_s: float = 0.25,
    refresh_s: float = 5.0,
    extra: Callable[[], dict[str, Any]] | None = None,
) -> AsyncIterator[str]:
    """Server-sent events: a full scene now, then again within `poll_s` of any new event
    (with the new events, so the page can play effects), and every `refresh_s` regardless so
    "idle" and "2m ago" stay true. The log is only re-read when its size changes."""
    offset = -1  # where the next unread event starts; -1 until the first scene is sent
    sent_at = 0.0
    while not await disconnected():
        size = path.stat().st_size if path.exists() else 0
        now = clock()
        if size != offset or now - sent_at >= refresh_s:
            fresh: list[Event] = []
            if offset < 0:
                offset = size
            elif size != offset:  # a half-written line stays unread until it is whole
                fresh, offset = await asyncio.to_thread(read_events, path, offset)
            events = await asyncio.to_thread(tail_events, path)
            view = scene(events, now)
            if extra is not None:
                view.update(extra())
            body = {"scene": view, "new": fresh[-50:]}
            yield f"data: {json.dumps(body, default=str)}\n\n"
            sent_at = now
        await asyncio.sleep(poll_s)
