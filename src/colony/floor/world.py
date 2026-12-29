"""The whole world the dashboard shows: the art contract's four rooms (`layout`), and a wing of
five more around them.

The wing is plain data from the system tier. Management furnishes only the four rooms of the
contract, so its forms stay small and its saved art keeps fitting. What the wing's furniture
does when someone clicks it is in the page (`static/play.js`).
"""

from __future__ import annotations

from typing import Any

from colony.floor import layout, wing

Cell = tuple[int, int]

W, H = 46, 25
ROOMS: dict[str, Cell] = {
    **layout.ROOMS,
    "library": (31, 1),
    "observatory": (31, 9),
    "garden": (1, 17),
    "lobby": (16, 17),
    "gallery": (31, 17),
}
WING = tuple(r for r in ROOMS if r not in layout.ROOMS)
DOORS: tuple[Cell, ...] = (
    *layout.DOORS,
    *layout.EXITS,
    (38, 8),
    (38, 16),
    (15, 20),
    (30, 20),
)
STATIONS: dict[str, Cell] = {
    **layout.STATIONS,
    "desk_front_desk": (23, 21),
    "desk_auditor": (42, 14),
}


def _grid() -> list[str]:
    """Nine rooms, three by three, with a door between neighbours."""

    def cell(x: int, y: int) -> str:
        return "#" if (x % 15 == 0 or y % 8 == 0) and (x, y) not in DOORS else "."

    return ["".join(cell(x, y) for x in range(W)) for y in range(H)]


GRID = _grid()


def room_of(x: int, y: int) -> str | None:
    w, h = layout.ROOM_SIZE
    for name, (rx, ry) in ROOMS.items():
        if rx <= x < rx + w and ry <= y < ry + h:
            return name
    return None


def fixtures() -> dict[Cell, str]:
    (x, y), (ax, ay) = STATIONS["desk_front_desk"], STATIONS["desk_auditor"]
    return {**layout.fixtures(), (x, y - 1): "counter", (ax, ay - 1): "desk"}


PLACEMENTS: dict[str, list[tuple[str, int, int]]] = {
    "library": [
        *(("tall_shelf", x, 1) for x in (32, 34, 40, 42)),
        ("lantern", 31, 1),
        ("lantern", 44, 1),
        ("lectern", 38, 4),
        ("globe", 43, 4),
        ("armchair", 34, 5),
        ("armchair", 36, 5),
        ("lantern", 32, 7),
        ("lantern", 44, 7),
    ],
    "observatory": [
        ("orrery", 38, 12),
        ("telescope", 43, 11),
        *(("crystal", x, y) for x, y in ((31, 9), (44, 9), (31, 15), (44, 15), (35, 9))),
        ("armchair", 34, 14),
        ("tall_shelf", 41, 9),
    ],
    "garden": [
        ("tree", 4, 20),
        ("pond", 10, 21),
        *(("flowers", x, y) for x, y in ((1, 18), (2, 22), (6, 22), (12, 18), (13, 22), (9, 18))),
        *(("mushrooms", x, y) for x, y in ((1, 23), (14, 17), (7, 20), (14, 23), (3, 17))),
        ("bench", 6, 18),
    ],
    "lobby": [
        ("gong", 18, 19),
        ("board", 27, 18),
        *(("lantern", x, y) for x, y in ((16, 17), (29, 17), (20, 23), (26, 23))),
        ("armchair", 17, 22),
        ("armchair", 29, 22),
        ("fern", 16, 23),
        ("fern", 29, 23),
        ("fern", 25, 17),
        ("fern", 21, 17),
    ],
    "gallery": [
        *(("frame", x, 17) for x in (32, 34, 41, 43)),
        ("frame", 35, 23),
        ("frame", 41, 23),
        *(("trophy", x, 21) for x in (33, 35, 37, 39, 41, 43)),
        ("lantern", 31, 18),
        ("lantern", 31, 23),
        ("lantern", 44, 23),
        ("bench", 38, 19),
    ],
}


def _drift(room: str, kind: str, rate: float, color: str, speed: float, life: float) -> Any:
    return {
        "room": room,
        "kind": kind,
        "rate": rate,
        "color": color,
        "speed": speed,
        "life_s": life,
    }


AMBIENT = [
    _drift("library", "motes", 3.0, "light_warm", -0.08, 6.0),
    _drift("observatory", "spores", 3.0, "accent", -0.12, 5.0),
    _drift("observatory", "motes", 3.0, "#cfe6ff", 0.02, 6.0),
    _drift("garden", "spores", 5.0, "#9dff9a", -0.15, 5.0),
    _drift("garden", "motes", 3.0, "#ffe9a3", -0.05, 6.0),
    _drift("lobby", "motes", 2.0, "light_warm", -0.08, 5.0),
    _drift("gallery", "motes", 2.0, "#ffe1b0", -0.06, 6.0),
]
TINT = {
    "library": "#100a06",
    "observatory": "#05071a",
    "garden": "#04120c",
    "lobby": "#0f0a0a",
    "gallery": "#0d0910",
}


def _beat(room: str, spots: list[Cell], poses: list[str], least: int, most: int) -> Any:
    return {"room": room, "spots": spots, "poses": poses, "min_s": least, "max_s": most}


BEATS = [
    _beat("library", [(34, 2), (41, 2), (38, 5), (35, 6), (42, 5)], ["read", "look"], 6, 15),
    _beat("observatory", [(42, 12), (37, 13), (39, 10), (33, 12)], ["look", "stand"], 5, 12),
    _beat("garden", [(5, 21), (8, 22), (12, 21), (11, 19), (6, 19)], ["sit", "stretch"], 6, 15),
    _beat("lobby", [(20, 20), (26, 20), (19, 22), (27, 20)], ["stand", "sip", "look"], 4, 10),
    _beat("gallery", [(33, 19), (36, 19), (41, 19), (43, 19)], ["look", "stand"], 5, 12),
]


def data() -> dict[str, Any]:
    """What the page adds to the art in use."""
    return {
        "floors": wing.floors(),
        "props": wing.props(),
        "placements": [{"prop": p, "x": x, "y": y} for ps in PLACEMENTS.values() for p, x, y in ps],
        "ambient": AMBIENT,
        "tint": TINT,
        "beats": BEATS,
    }
