"""Animation curves. Written by the executor agent (qwen3:8b)."""

from __future__ import annotations


def lerp(a: float, b: float, t: float) -> float:
    t = max(0, min(1, t))
    return a + (b - a) * t


def smooth(t: float) -> float:
    t = max(0, min(1, t))
    return 3 * t**2 - 2 * t**3


def hop(t: float) -> float:
    t = max(0, min(1, t))
    return 4 * t * (1 - t)
