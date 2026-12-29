"""Shortest walk on the tile grid. Written by the executor agent (qwen3:8b)."""

from __future__ import annotations

from collections import deque


def route(grid: list[str], start: tuple[int, int], goal: tuple[int, int]) -> list[tuple[int, int]]:
    if (
        not grid
        or not (0 <= start[0] < len(grid[0]) and 0 <= start[1] < len(grid))
        or not (0 <= goal[0] < len(grid[0]) and 0 <= goal[1] < len(grid))
        or grid[start[1]][start[0]] == "#"
        or grid[goal[1]][goal[0]] == "#"
    ):
        return []

    if start == goal:
        return [start]

    rows, cols = len(grid), len(grid[0])
    directions = [(-1, 0), (1, 0), (0, -1), (0, 1)]
    came_from: dict[tuple[int, int], tuple[int, int]] = {}
    queue: deque[tuple[int, int]] = deque([start])
    seen = {start}

    while queue:
        x, y = queue.popleft()
        for dx, dy in directions:
            nxt = (x + dx, y + dy)
            nx, ny = nxt
            if 0 <= nx < cols and 0 <= ny < rows and nxt not in seen and grid[ny][nx] != "#":
                came_from[nxt] = (x, y)
                if nxt == goal:
                    path = [nxt]
                    while path[-1] != start:
                        path.append(came_from[path[-1]])
                    return path[::-1]
                seen.add(nxt)
                queue.append(nxt)

    return []
