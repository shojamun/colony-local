"""Deterministic particle bursts. Written by the executor agent (qwen3:8b)."""

from __future__ import annotations

import math


def burst(
    n: int,
    seed: int,
    t: float,
    origin: tuple[float, float] = (0.0, 0.0),
    speed: float = 60.0,
    gravity: float = 120.0,
) -> list[tuple[float, float]]:
    if n <= 0 or t < 0:
        return []
    state = seed
    particles = []
    for i in range(n):
        state = (state * 1103515245 + 12345) % 2147483648
        u = state / 2147483648
        s = speed * (0.5 + 0.5 * u)
        a = 2 * math.pi * i / n
        x = origin[0] + math.cos(a) * s * t
        y = origin[1] + math.sin(a) * s * t + 0.5 * gravity * t * t
        particles.append((x, y))
    return particles


def fade(t: float, life: float) -> float:
    if life <= 0:
        return 0.0
    opacity = 1.0 - t / life
    return max(0.0, min(1.0, opacity))
