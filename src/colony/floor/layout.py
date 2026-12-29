"""The floor: four rooms, the doors between them, and where every station is.

Shared by the scene (where agents go) and the art contract (where props may stand).
"""

from __future__ import annotations

W, H = 31, 17
FEED_LINES = 12
BENCHES = 3  # workers beyond this share benches
TEAM = ("executor", "tester", "lead")  # one of each per worker; the lead is middle management
STAFF = (
    "researcher",
    "manager",
    "best_practice",
    "quality",
    "art_director",
    "reporter",
    "log_reviewer",  # the resolver
    "efficiency",
    "front_desk",
    "auditor",
)

ROOMS = {
    "workshop": (1, 1),
    "management": (16, 1),
    "system": (1, 9),
    "breakroom": (16, 9),
}

STATIONS: dict[str, tuple[int, int]] = {
    "desk_manager": (19, 3),
    "desk_best_practice": (26, 3),
    "inbox": (22, 6),
    "desk_researcher": (26, 6),
    "desk_quality": (29, 5),
    "desk_art_director": (29, 3),
    "desk_reporter": (17, 5),
    "desk_log_reviewer": (4, 12),
    "desk_efficiency": (11, 12),
    "breakroom": (22, 12),
}
for _b in range(1, BENCHES + 1):
    _x = 3 + 4 * (_b - 1)
    STATIONS[f"workbench_{_b}"] = (_x, 2)
    STATIONS[f"test_bench_{_b}"] = (_x + 1, 4)
    STATIONS[f"desk_executor-{_b}"] = (_x - 1, 6)
    STATIONS[f"desk_tester-{_b}"] = (_x + 1, 6)
    STATIONS[f"desk_lead-{_b}"] = (_x, 7)  # the squad lead stands behind the squad


def floor() -> list[str]:
    """Four rooms around a cross-shaped wall, with one door between each pair of rooms."""
    rows = [["." for _ in range(W)] for _ in range(H)]
    for x in range(W):
        rows[0][x] = rows[H - 1][x] = rows[8][x] = "#"
    for y in range(H):
        rows[y][0] = rows[y][W - 1] = rows[y][15] = "#"
    for x, y in ((7, 8), (23, 8), (15, 4), (15, 12)):  # doors
        rows[y][x] = "."
    return ["".join(r) for r in rows]


GRID = floor()


ROOM_SIZE = (14, 7)  # interior tiles; ROOMS holds each room's top-left interior tile
DOORS = ((7, 8), (23, 8), (15, 4), (15, 12))
EXITS = ((30, 6), (30, 12), (7, 16), (23, 16))  # to the rooms around these (`world`)


def room_of(x: int, y: int) -> str | None:
    for name, (rx, ry) in ROOMS.items():
        if rx <= x < rx + ROOM_SIZE[0] and ry <= y < ry + ROOM_SIZE[1]:
            return name
    return None


def fixtures() -> dict[tuple[int, int], str]:
    """Furniture that belongs to a station: one tile north of where the agent stands."""
    kinds = {
        "workbench": "workbench",
        "test_bench": "test_bench",
        "desk": "desk",
        "inbox": "inbox",
        "breakroom": "stove",
    }
    out = {}
    for name, (x, y) in STATIONS.items():
        kind = next(v for k, v in kinds.items() if name.startswith(k))
        out[(x, y - 1)] = kind
    return out


def keep_clear() -> frozenset[tuple[int, int]]:
    """Cells decor may never use: stations, their furniture, doors and the cells by doors."""
    cells = set(STATIONS.values()) | set(fixtures())
    for x, y in (*DOORS, *EXITS):
        cells |= {(x, y), (x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)}
    return frozenset(cells)


def walk_grid(blocked: frozenset[tuple[int, int]] = frozenset()) -> list[str]:
    """GRID with furniture and `blocked` cells marked as walls, for routing."""
    solid = set(fixtures()) | set(blocked)
    return [
        "".join("#" if (x, y) in solid else c for x, c in enumerate(row))
        for y, row in enumerate(GRID)
    ]
