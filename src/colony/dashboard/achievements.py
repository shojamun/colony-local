"""Achievements from log events. Written by the executor agent (qwen3:8b); review fixed a
second five-job streak listing "streak-5" twice."""

from __future__ import annotations

from typing import Any

from colony.models import WORKER_MODEL


def _handle_worker_finished(
    event: dict[str, Any],
    achievements: list[str],
    first_job: Any,
    comeback: Any,
    streak_count: int,
    streak_started: bool,
) -> tuple[Any, Any, int, bool]:
    stage = event.get("stage", "")
    if stage == "done":
        if first_job is None:
            first_job = True
            achievements.append("first-job")
        if comeback is None and event.get("attempts", 0) >= 2:
            comeback = True
            achievements.append("comeback")
        if streak_started:
            streak_count += 1
            if streak_count == 5 and "streak-5" not in achievements:
                achievements.append("streak-5")
        else:
            streak_started = True
            streak_count = 1
    else:
        streak_started = False
        streak_count = 0
    return first_job, comeback, streak_count, streak_started


def unlocked(events: list[dict[str, Any]]) -> list[str]:
    achievements: list[str] = []
    first_job = None
    clean_code = None
    comeback = None
    big_brain = None
    game_on = None
    streak_count = 0
    streak_started = False

    for event in events:
        if "event" not in event:
            continue

        event_type = event["event"]

        if event_type == "worker.finished":
            first_job, comeback, streak_count, streak_started = _handle_worker_finished(
                event, achievements, first_job, comeback, streak_count, streak_started
            )
        elif event_type == "lint.run":
            if event.get("issues", 0) == 0 and clean_code is None:
                clean_code = True
                achievements.append("clean-code")
        elif event_type == "model.call":
            if event.get("model", WORKER_MODEL) != WORKER_MODEL and big_brain is None:
                big_brain = True
                achievements.append("big-brain")
        elif event_type == "gpu.yield" and game_on is None:
            game_on = True
            achievements.append("game-on")

    return achievements
