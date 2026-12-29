"""Pixel-art helpers. Written by the executor agent (qwen3:8b)."""

from __future__ import annotations


def pixels(rows: list[str], palette: dict[str, str]) -> list[tuple[int, int, str]]:
    for row in rows:
        for ch in row:
            if ch != "." and ch not in palette:
                raise ValueError(f"Character {ch} missing from palette")
    result = []
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch != ".":
                result.append((x, y, palette[ch]))
    return result


def mirror(rows: list[str]) -> list[str]:
    return [row[::-1] for row in rows]


def outline(rows: list[str], ink: str) -> list[str]:
    height = len(rows)
    width = len(rows[0]) if height > 0 else 0
    padded = [["."] * (width + 2) for _ in range(height + 2)]
    for y in range(height):
        for x in range(width):
            padded[y + 1][x + 1] = rows[y][x]
    result = [["."] * (width + 2) for _ in range(height + 2)]
    for y in range(height + 2):
        for x in range(width + 2):
            if padded[y][x] != ".":
                result[y][x] = padded[y][x]
            else:
                for dy, dx in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < height + 2 and 0 <= nx < width + 2 and padded[ny][nx] != ".":
                        result[y][x] = ink
                        break
    return ["".join(row) for row in result]
