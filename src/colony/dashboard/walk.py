"""Walk and idle animation frames. Written by the executor agent (qwen3:8b)."""

from __future__ import annotations


def lift(rows: list[str], side: str) -> list[str]:
    if side not in ("left", "right"):
        raise ValueError("Invalid side")
    width = len(rows[0])
    result = [row for row in rows]
    last_row = result[-1]
    if side == "left":
        half = width // 2
        for i in range(half):
            last_row = last_row[:i] + "." + last_row[i + 1 :]
    else:  # side == "right"
        half = width // 2
        for i in range(half, width):
            last_row = last_row[:i] + "." + last_row[i + 1 :]
    result[-1] = last_row
    return result


def bob(rows: list[str]) -> list[str]:
    if not rows:
        return []
    return [*rows[1:], "." * len(rows[0])]


def walk_frames(rows: list[str]) -> list[list[str]]:
    return [rows, lift(rows, "right"), rows, lift(rows, "left")]


def idle_frames(rows: list[str]) -> list[list[str]]:
    return [rows, bob(rows)]
