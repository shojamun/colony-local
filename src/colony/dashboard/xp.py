"""Experience points and levels. Written by the executor agent (qwen3:14b)."""

from __future__ import annotations

from typing import Any


def xp_for(event: dict[str, Any]) -> int:
    if event.get("event") == "worker.finished" and event.get("stage") == "done":
        return 100
    if event.get("event") == "test.run" and event.get("failed") == 0 and event.get("passed", 0) > 0:
        return 10
    if event.get("event") == "lint.run" and event.get("issues") == 0:
        return 20
    return 0


def level(xp: int) -> int:
    if xp < 0:
        return 0
    L = 0
    while xp >= 50 * L * (L + 1):
        L += 1
    return L - 1


def progress(xp: int) -> float:
    if xp < 0:
        return 0.0
    L = level(xp)
    start = 50 * L * (L + 1)
    next_start = 50 * (L + 1) * (L + 2)
    if next_start == start:
        return 0.0
    return min(1.0, (xp - start) / (next_start - start))


def tally(events: list[dict[str, Any]], key: str) -> dict[str, int]:
    result: dict[str, int] = {}
    for event in events:
        value = event.get(key)
        if isinstance(value, str) and value:
            xp = xp_for(event)
            if value in result:
                result[value] += xp
            else:
                result[value] = xp
    return result
