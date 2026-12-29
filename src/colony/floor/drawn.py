"""What the floor looked like before anyone replaced a slot: the tiles and props, drawn in code.
Plain data in the shape of the art contract (`art`), which checks it."""

from __future__ import annotations

from typing import Any

from colony.studio.pixels import scatter

TILE_PX = 14  # art pixels per tile side (drawn at 2x: 28 screen px)


class Canvas:
    def __init__(self, w: int, h: int, fill: str = ".") -> None:
        self.px = [[fill] * w for _ in range(h)]

    def rect(self, x: int, y: int, w: int, h: int, c: int | str) -> Canvas:
        for yy in range(max(0, y), min(len(self.px), y + h)):
            for xx in range(max(0, x), min(len(self.px[0]), x + w)):
                self.px[yy][xx] = str(c)
        return self

    def dot(self, x: int, y: int, c: int | str) -> Canvas:
        return self.rect(x, y, 1, 1, c)

    def box(self, x: int, y: int, w: int, h: int, fill: int, edge: int) -> Canvas:
        self.rect(x, y, w, h, edge)
        return self.rect(x + 1, y + 1, w - 2, h - 2, fill)

    def sprite(self, ramp: list[str]) -> dict[str, Any]:
        return {"ramp": ramp, "rows": ["".join(r) for r in self.px]}


def _tile(fn: Any, ramp: list[str]) -> dict[str, Any]:
    n = TILE_PX
    rows = ["".join(str(fn(x, y)) for x in range(n)) for y in range(n)]
    return {"ramp": ramp, "rows": rows}


def _plate(x: int, y: int) -> int:  # riveted iron plates
    if x == 0 or y == 0:
        return 0
    if (x, y) in ((2, 2), (11, 2), (2, 11), (11, 11)):
        return 3
    if x == 13 or y == 13:
        return 2
    return 2 if scatter(x, y, 1) < 70 else 1


def _planks(x: int, y: int) -> int:  # warm wooden boards, staggered ends
    band = y // 4
    if y % 4 == 3:
        return 0
    end = (5 + band * 6) % 14
    if x == end:
        return 0
    grain = scatter(x // 3, y, band) < 260
    return 3 if (grain and y % 4 == 0) else (2 if grain else 1)


def _grate(x: int, y: int) -> int:  # metal grate over glowing conduits
    if x % 7 == 0 or y % 7 == 0:
        return 2
    if (x + y) % 2 == 0:
        return 1
    return 3 if y in (3, 10) and scatter(x, y, 5) < 450 else 0


def _flags(x: int, y: int) -> int:  # irregular flagstones
    seeds = ((3, 3), (10, 2), (5, 10), (12, 9), (0, 13), (14, 7))
    d = sorted(((x - sx) ** 2 + (y - sy) ** 2, i) for i, (sx, sy) in enumerate(seeds))
    if d[1][0] - d[0][0] <= 6:
        return 0
    return 3 if scatter(x, y, d[0][1]) < 90 else (2 if d[0][1] % 2 else 1)


def _brick(x: int, y: int) -> int:
    row = y // 4
    if y % 4 == 3 or (x + (4 if row % 2 else 0)) % 8 == 7:
        return 0
    return 2 if y % 4 == 0 else (1 if scatter(x // 8, row, 3) < 500 else 2)


def _prop(
    c: Canvas, ramp: list[str], light: str = "", radius: float = 0, flicker: float = 0
) -> dict[str, Any]:
    glow = {"color": light, "radius": radius, "flicker": flicker} if light else None
    return {"sprite": c.sprite(ramp), "light": glow}


def tiles() -> dict[str, Any]:
    return {
        "floors": {
            "workshop": _tile(_plate, ["floor_edge", "floor", "floor_alt", "iron_light"]),
            "management": _tile(_planks, ["#140f0c", "#2a1d16", "#33241b", "#3e2c20"]),
            "system": _tile(_grate, ["void", "#121620", "iron", "#1f6d80"]),
            "breakroom": _tile(_flags, ["floor_edge", "#241f2a", "#2b2532", "#3a3242"]),
        },
        "wall": _tile(_brick, ["wall_shadow", "wall", "wall_top"]),
    }


def props() -> dict[str, Any]:
    return {"props": _machines() | _furniture()}


def _machines() -> dict[str, Any]:
    r_wood = ["wood_dark", "wood", "trim", "iron", "iron_light", "glow", "light_cool"]
    props: dict[str, Any] = {}

    c = Canvas(28, 16).rect(1, 5, 26, 3, 1).rect(1, 5, 26, 1, 2).rect(1, 8, 26, 1, 0)
    c.rect(3, 9, 2, 7, 0).rect(23, 9, 2, 7, 0).rect(5, 12, 18, 1, 0)
    c.rect(4, 2, 5, 3, 3).rect(5, 1, 3, 1, 4).rect(13, 3, 1, 2, 4).rect(12, 2, 3, 1, 4)
    c.rect(18, 1, 6, 4, 3).rect(19, 2, 4, 2, 5).rect(10, 4, 2, 1, 2)
    props["workbench"] = _prop(c, r_wood, "glow", 1.4, 0.5)

    c = Canvas(14, 18).box(1, 2, 12, 16, 3, 0).rect(2, 3, 10, 7, 0).rect(3, 4, 8, 5, 6)
    c.rect(3, 5, 8, 1, 4).rect(3, 7, 5, 1, 4).dot(3, 12, 5).dot(5, 12, 6).rect(8, 12, 3, 1, 4)
    c.rect(2, 14, 10, 1, 0).rect(5, 0, 1, 2, 4).dot(5, 0, 6)
    props["test_bench"] = _prop(c, r_wood, "light_cool", 1.5, 0.15)

    r_desk = ["wood_dark", "wood", "trim", "paper", "light_warm", "iron"]
    c = Canvas(14, 12).rect(0, 4, 14, 3, 1).rect(0, 4, 14, 1, 2).rect(1, 7, 2, 5, 0)
    c.rect(11, 7, 2, 5, 0).rect(3, 2, 5, 2, 3).rect(4, 1, 4, 1, 3).rect(10, 1, 1, 3, 5).dot(
        10, 0, 4
    )
    props["desk"] = _prop(c, r_desk, "light_warm", 1.1, 0.45)

    c = Canvas(12, 12).box(0, 3, 12, 9, 1, 0).rect(0, 3, 12, 2, 2).rect(5, 6, 2, 2, 3)
    c.rect(2, 1, 8, 2, 3).rect(3, 0, 6, 1, 3)
    props["inbox"] = _prop(c, r_desk)

    r_stove = ["wall_shadow", "iron", "iron_light", "glow", "light_warm", "trim"]
    c = Canvas(14, 18).box(1, 5, 12, 13, 1, 0).rect(3, 9, 8, 5, 0).rect(4, 10, 6, 3, 3)
    c.rect(5, 11, 4, 2, 4).rect(1, 5, 12, 1, 2).rect(9, 0, 3, 5, 1).rect(9, 0, 3, 1, 2)
    c.rect(2, 16, 10, 1, 5)
    props["stove"] = _prop(c, r_stove, "glow", 3.0, 0.6)
    return props


def _furniture() -> dict[str, Any]:
    props: dict[str, Any] = {}
    r_shelf = ["wood_dark", "wood", "red", "moss", "accent", "paper", "trim"]
    c = Canvas(14, 26).box(0, 0, 14, 26, 1, 0)
    for i, sy in enumerate((2, 9, 16)):
        c.rect(1, sy + 6, 12, 1, 0)
        for bx in range(2, 12, 2):
            col = 2 + (scatter(bx, sy, i) % 5)
            h = 4 + scatter(bx, sy, 9) % 3
            c.rect(bx, sy + 6 - h, 2 if bx < 11 else 1, h, col)
    c.rect(0, 0, 14, 1, 6)
    props["bookshelf"] = _prop(c, r_shelf)

    r_lamp = ["wall_shadow", "iron", "trim", "light_warm", "glow"]
    c = Canvas(6, 18).rect(2, 6, 2, 11, 1).rect(0, 17, 6, 1, 0).rect(1, 1, 4, 5, 2)
    c.rect(2, 2, 2, 3, 3).dot(2, 4, 4).rect(2, 0, 2, 1, 1)
    props["lamp"] = _prop(c, r_lamp, "light_warm", 3.2, 0.35)

    r_srv = ["wall_shadow", "iron", "iron_light", "light_cool", "moss", "red"]
    c = Canvas(14, 26).box(0, 0, 14, 26, 1, 0)
    for i, sy in enumerate(range(2, 24, 4)):
        c.rect(2, sy, 10, 3, 0).rect(2, sy, 10, 1, 2)
        c.dot(3, sy + 1, 3 + (i % 3)).dot(5, sy + 1, 3 + ((i + 1) % 3)).rect(8, sy + 1, 3, 1, 1)
    props["server"] = _prop(c, r_srv, "light_cool", 2.0, 0.2)

    r_core = ["wall_shadow", "iron", "iron_light", "accent", "#e7d2ff", "trim"]
    c = Canvas(12, 26).rect(1, 20, 10, 6, 1).rect(0, 24, 12, 2, 0).rect(2, 20, 8, 1, 2)
    c.rect(3, 4, 6, 15, 3).rect(4, 2, 4, 2, 3).rect(5, 0, 2, 2, 3).rect(5, 5, 2, 12, 4)
    c.rect(2, 10, 1, 4, 5).rect(9, 10, 1, 4, 5)
    props["core"] = _prop(c, r_core, "accent", 3.6, 0.25)

    r_bar = ["wood_dark", "wood", "trim", "iron"]
    c = Canvas(10, 13).box(0, 0, 10, 13, 1, 0).rect(0, 2, 10, 1, 3).rect(0, 9, 10, 1, 3)
    c.rect(1, 0, 8, 1, 2)
    props["barrel"] = _prop(c, r_bar)
    c = Canvas(12, 11).box(0, 0, 12, 11, 1, 0).rect(1, 5, 10, 1, 0).rect(5, 1, 1, 9, 0)
    c.rect(0, 0, 12, 1, 2)
    props["crate"] = _prop(c, r_bar)

    r_plant = ["wood_dark", "trim", "moss", "#5f9e6a", "#2b4a33"]
    c = Canvas(10, 16).rect(2, 11, 6, 5, 1).rect(2, 11, 6, 1, 0)
    for lx, ly, lw in ((4, 1, 2), (2, 3, 6), (1, 5, 8), (2, 7, 6), (3, 9, 4)):
        c.rect(lx, ly, lw, 2, 2 + (lx % 3))
    props["plant"] = _prop(c, r_plant)

    r_couch = ["wood_dark", "#5a2a3a", "#7a3a4e", "trim"]
    c = Canvas(28, 12).box(0, 2, 28, 10, 1, 0).rect(2, 3, 24, 3, 2).rect(1, 7, 26, 3, 1)
    c.rect(0, 2, 3, 10, 1).rect(25, 2, 3, 10, 1).rect(2, 11, 2, 1, 3).rect(24, 11, 2, 1, 3)
    props["couch"] = _prop(c, r_couch)

    r_pipe = ["wall_shadow", "iron", "iron_light", "trim", "light_cool"]
    c = Canvas(14, 20).rect(2, 0, 4, 20, 1).rect(3, 0, 1, 20, 2).rect(8, 4, 3, 16, 1)
    c.rect(9, 4, 1, 16, 2).rect(1, 6, 6, 2, 3).rect(7, 12, 5, 2, 3).dot(9, 15, 4)
    props["pipes"] = _prop(c, r_pipe)
    return props
