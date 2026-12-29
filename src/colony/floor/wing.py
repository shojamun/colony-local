"""The wing's floors and furniture, drawn in code like `drawn`. Colours are named only where the
art contract guarantees the name, so a new palette from management always fits."""

from __future__ import annotations

from typing import Any

from colony.floor.drawn import Canvas, _prop, _tile
from colony.studio.pixels import scatter


def _parquet(x: int, y: int) -> int:  # library: herringbone oak
    if (x + y) % 7 == 0 or (x - y) % 14 == 0:
        return 0
    return 2 if (x + y) // 7 % 2 else (3 if scatter(x, y, 4) < 90 else 1)


def _sky(x: int, y: int) -> int:  # observatory: dark glass with stars under it
    if x == 0 or y == 0:
        return 1
    star = scatter(x, y, 11)
    return 3 if star < 16 else (2 if star < 60 else 0)


def _grass(x: int, y: int) -> int:
    blade = scatter(x, y // 2, 7)
    return 3 if blade < 60 else (2 if blade < 330 else (0 if blade > 860 else 1))


def _checker(x: int, y: int) -> int:  # lobby: worn checkerboard
    if x % 7 == 0 or y % 7 == 0:
        return 0
    worn = scatter(x, y, 2) < 80
    return (2 if (x // 7 + y // 7) % 2 else 1) + (1 if worn else 0)


def _marble(x: int, y: int) -> int:
    if x == 13 or y == 13:
        return 0
    return 3 if (x * 2 + y + scatter(x // 3, y // 3, 6) // 300) % 17 == 0 else 1 + (y < 1 or x < 1)


def floors() -> dict[str, Any]:
    return {
        "library": _tile(_parquet, ["#120c08", "#2b1c12", "#36241a", "#4a3220"]),
        "observatory": _tile(_sky, ["#080b1e", "#141a38", "#2a3566", "#9fb8ff"]),
        "garden": _tile(_grass, ["#0a1a10", "#10261a", "#183624", "#2c5a38"]),
        "lobby": _tile(_checker, ["#0e0a0c", "#241a1e", "#33262a", "#43343a"]),
        "gallery": _tile(_marble, ["#121018", "#24212e", "#2f2b3a", "#474058"]),
    }


def props() -> dict[str, Any]:
    return _study() | _sky_room() | _green() | _hall()


WOOD = ["#1d130c", "#3b2718", "#5a3d24", "trim"]


def _study() -> dict[str, Any]:
    out: dict[str, Any] = {}
    c = Canvas(28, 28).box(0, 0, 28, 28, 1, 0).rect(0, 0, 28, 2, 3)
    for i, sy in enumerate((3, 9, 15, 21)):
        c.rect(1, sy + 5, 26, 1, 0)
        x = 2
        while x < 25:
            w = 1 + scatter(x, i, 3) % 2 + (scatter(x, i, 8) < 300)
            h = 3 + scatter(x, i, 5) % 3
            c.rect(x, sy + 5 - h, w, h, 4 + scatter(x, i, 1) % 4)
            x += w + (scatter(x, i, 2) < 200)
    c.rect(20, 2, 1, 26, 2).rect(24, 2, 1, 26, 2)  # the ladder
    for ly in range(4, 28, 4):
        c.rect(20, ly, 5, 1, 2)
    out["tall_shelf"] = _prop(c, [*WOOD, "#8a3b3b", "#3f6b4a", "#4b5a9a", "#c9b27a"])

    c = Canvas(14, 18).rect(6, 8, 2, 8, 1).rect(3, 16, 8, 2, 0).rect(3, 15, 8, 1, 2)
    c.rect(1, 5, 12, 3, 1).rect(1, 7, 12, 1, 0).rect(1, 3, 5, 3, 4).rect(8, 3, 5, 3, 4)
    c.rect(6, 4, 2, 3, 5).rect(2, 4, 3, 1, 5).rect(9, 4, 3, 1, 5).rect(1, 2, 4, 1, 4)
    out["lectern"] = _prop(c, [*WOOD, "#efe4c8", "#a8946c"], "light_warm", 4.2, 0.3)

    c = Canvas(12, 18).rect(5, 13, 2, 3, 1).rect(2, 16, 8, 2, 0).rect(2, 16, 8, 1, 3)
    for y, x, w in ((1, 4, 4), (2, 2, 8), (3, 1, 10), (4, 1, 10), (5, 0, 12), (6, 0, 12)):
        c.rect(x, y, w, 1, 4).rect(x, 13 - y, w, 1, 4)
    c.rect(2, 3, 3, 3, 5).rect(4, 6, 3, 3, 5).rect(8, 4, 2, 4, 5).rect(3, 2, 2, 1, 6)
    out["globe"] = _prop(c, [*WOOD, "#23557a", "#5f9e6a", "#a8d8f0"])

    c = Canvas(14, 14).box(1, 0, 12, 12, 1, 0).rect(3, 2, 8, 5, 2).rect(3, 7, 8, 3, 3)
    c.rect(0, 5, 3, 7, 1).rect(11, 5, 3, 7, 1).rect(0, 5, 3, 1, 3).rect(11, 5, 3, 1, 3)
    c.rect(1, 12, 2, 2, 0).rect(11, 12, 2, 2, 0)
    out["armchair"] = _prop(c, ["#1a0c10", "#5a2434", "#7a3448", "#954a5e"])

    c = Canvas(26, 10).rect(0, 3, 26, 3, 1).rect(0, 3, 26, 1, 2).rect(2, 6, 2, 4, 0)
    c.rect(22, 6, 2, 4, 0).rect(3, 7, 20, 1, 0)
    out["bench"] = _prop(c, WOOD)

    c = Canvas(8, 22).rect(3, 7, 2, 13, 1).rect(1, 20, 6, 2, 0).rect(1, 1, 6, 7, 0)
    c.rect(2, 2, 4, 5, 3).rect(3, 3, 2, 3, 4).rect(3, 0, 2, 1, 2).rect(2, 20, 4, 1, 2)
    out["lantern"] = _prop(
        c, ["#14121a", "#34303f", "#6c6878", "light_warm", "#fff1cf"], "light_warm", 3.6, 0.35
    )
    return out


def _sky_room() -> dict[str, Any]:
    out: dict[str, Any] = {}
    brass = ["#1b1410", "#5a4326", "trim", "#d8b46a", "#fff0c0"]
    c = Canvas(26, 28)
    for i in range(16):  # the tube, up to the right
        c.rect(5 + i, 17 - i, 5, 4, 1).rect(5 + i, 17 - i, 5, 1, 3).rect(5 + i, 20 - i, 5, 1, 0)
    c.rect(20, 0, 6, 5, 2).rect(22, 1, 3, 2, 4).rect(2, 19, 5, 4, 2).rect(1, 21, 3, 3, 0)
    for i in range(10):  # three legs
        c.rect(12 - i // 2, 17 + i, 1, 1, 2).rect(13, 17 + i, 1, 1, 1).rect(
            14 + i // 2, 17 + i, 1, 1, 2
        )
    c.rect(11, 15, 5, 3, 2)
    out["telescope"] = _prop(c, brass, "light_cool", 1.6, 0.1)

    c = Canvas(28, 22).rect(12, 12, 4, 7, 1).rect(12, 12, 1, 7, 3).rect(7, 19, 14, 3, 0)
    c.rect(8, 19, 12, 1, 2)
    for x in range(28):  # a ring, seen at an angle
        off = int((1 - ((x - 13.5) / 14) ** 2) ** 0.5 * 4)
        c.dot(x, 9 - off, 2).dot(x, 9 + off, 3)
    c.rect(11, 6, 6, 6, 3).rect(12, 5, 4, 8, 3).rect(12, 7, 3, 3, 4)
    out["orrery"] = _prop(c, brass, "light_warm", 4.2, 0.12)

    c = Canvas(12, 18).rect(1, 14, 10, 4, 0).rect(2, 14, 8, 1, 1)
    c.rect(4, 2, 4, 13, 2).rect(5, 0, 2, 2, 3).rect(4, 3, 1, 11, 3).rect(7, 3, 1, 11, 1)
    c.rect(1, 8, 3, 7, 2).rect(1, 8, 1, 6, 3).rect(8, 6, 3, 9, 1).rect(9, 5, 1, 8, 2)
    out["crystal"] = _prop(c, ["#0d1024", "#2f4a9a", "#5a86e8", "#cfe6ff"], "#7aa2ff", 3.2, 0.12)
    return out


def _green() -> dict[str, Any]:
    out: dict[str, Any] = {}
    leaf = ["#0b1f14", "#17402a", "#24663f", "#3f9a5c", "#a8f0a0", "#2a1b12", "#4a3220"]
    c = Canvas(28, 28).rect(12, 15, 4, 11, 6).rect(12, 15, 1, 11, 5).rect(9, 25, 10, 2, 5)
    for cx, cy, r in ((14, 8, 8), (7, 11, 6), (21, 11, 6), (14, 13, 6)):
        for y in range(28):
            for x in range(28):
                d = (x - cx) ** 2 + (y - cy) ** 2
                if d <= r * r:
                    shade = 3 if y < cy - r // 3 else (2 if y < cy + r // 3 else 1)
                    c.dot(x, y, 4 if scatter(x, y, r) < 35 else shade)
    out["tree"] = _prop(c, leaf, "#8dffa0", 4.4, 0.08)

    c = Canvas(28, 16)
    for y in range(16):
        for x in range(28):
            far = ((x - 13.5) / 14) ** 2 + ((y - 7.5) / 8) ** 2
            if far <= 1:
                rim = far > 0.72
                c.dot(x, y, (1 if scatter(x // 3, y // 2, 2) < 500 else 0) if rim else 2 + (y < 6))
    c.rect(7, 5, 3, 1, 4).rect(17, 9, 4, 1, 4).rect(12, 11, 2, 1, 4)
    out["pond"] = _prop(
        c, ["#2a2a34", "#45455a", "#0f4a5e", "#17657c", "light_cool"], "light_cool", 3.0, 0.1
    )

    c = Canvas(12, 8).rect(1, 5, 10, 3, 0)
    for x in (2, 5, 8):
        c.rect(x, 3, 1, 3, 1).dot(x + 1, 4, 1)
    out["flowers"] = _prop(c, ["#2a1b12", "#3f9a5c"])
    c = Canvas(12, 14).rect(1, 11, 10, 3, 0)
    for x, y, petal in ((1, 2, 2), (5, 0, 3), (8, 4, 4)):
        c.rect(x + 1, y + 3, 1, 9 - y, 1).rect(x, y, 3, 3, petal).dot(x + 1, y + 1, 5)
    out["bloom"] = _prop(
        c, ["#2a1b12", "#3f9a5c", "#ff7fb0", "#b48bff", "#ffb45e", "#fff6c8"], "#ff9fd0", 1.8, 0.1
    )

    c = Canvas(12, 10).rect(3, 5, 2, 5, 1).rect(1, 3, 6, 2, 2).rect(2, 2, 4, 1, 3)
    c.rect(8, 7, 1, 3, 1).rect(7, 5, 4, 2, 2).dot(8, 5, 3)
    out["mushrooms"] = _prop(c, ["#0b1f14", "#cfe8dc", "#2fb6c8", "#b6fbff"], "#5fe0ff", 2.2, 0.15)

    c = Canvas(12, 17).rect(3, 12, 6, 5, 6).rect(3, 12, 6, 1, 5)
    for x, y, w in ((5, 0, 2), (3, 2, 6), (1, 4, 4), (7, 4, 4), (0, 6, 5), (7, 7, 5), (2, 9, 8)):
        c.rect(x, y, w, 2, 2 + (x + y) % 2)
    out["fern"] = _prop(c, leaf)
    return out


def _hall() -> dict[str, Any]:
    out: dict[str, Any] = {}
    c = Canvas(28, 16).rect(0, 4, 28, 3, 2).rect(0, 4, 28, 1, 3).box(1, 7, 26, 9, 1, 0)
    c.rect(4, 9, 8, 5, 2).rect(16, 9, 8, 5, 2).rect(20, 2, 5, 2, 3).rect(21, 1, 3, 1, 3)
    c.dot(22, 0, 4).rect(4, 2, 6, 2, 4).rect(5, 1, 5, 1, 4)
    out["counter"] = _prop(c, [*WOOD, "#efe4c8"], "light_warm", 2.4, 0.2)

    c = Canvas(24, 26).rect(1, 2, 2, 24, 1).rect(21, 2, 2, 24, 1).rect(0, 1, 24, 2, 2)
    c.rect(0, 24, 5, 2, 0).rect(19, 24, 5, 2, 0).rect(8, 3, 1, 4, 0).rect(15, 3, 1, 4, 0)
    for y in range(26):
        for x in range(24):
            d = (x - 11.5) ** 2 + (y - 14) ** 2
            if d <= 64:
                c.dot(x, y, 5 if d < 7 else (3 if d > 46 else 4))
    out["gong"] = _prop(c, [*WOOD, "#c98f3c", "#ffe09a"], "light_warm", 2.0, 0.1)

    c = Canvas(26, 26).rect(3, 18, 2, 8, 0).rect(21, 18, 2, 8, 0).box(0, 1, 26, 18, 2, 1)
    for x, y, w, h, ink in ((3, 4, 6, 5, 4), (11, 3, 5, 6, 5), (18, 5, 5, 4, 4), (5, 11, 7, 5, 5)):
        c.rect(x, y, w, h, ink).rect(x + 1, y + 2, w - 2, 1, 0).dot(x + w // 2, y, 6)
    c.rect(15, 11, 6, 5, 4).rect(16, 13, 4, 1, 0).dot(18, 11, 6)
    out["board"] = _prop(c, [*WOOD, "#efe4c8", "#cfe0b8", "#e0564a"], "light_warm", 1.8, 0.1)

    c = Canvas(26, 28).rect(4, 22, 2, 6, 0).rect(20, 22, 2, 6, 0).box(0, 0, 26, 24, 2, 0)
    c.rect(1, 1, 24, 1, 4).box(3, 3, 20, 18, 3, 1)
    out["frame"] = _prop(
        c, ["#1b1410", "#5a4326", "trim", "#0b0a12", "#d8b46a"], "light_warm", 1.9, 0.05
    )

    stone = ["#1c1a26", "#3a3648", "#5c5670", "#7d2f3a"]
    stand = Canvas(14, 24).rect(2, 14, 10, 9, 1).rect(1, 13, 12, 2, 2).rect(1, 22, 12, 2, 0)
    stand.rect(5, 16, 4, 3, 3)
    out["trophy"] = _prop(stand, stone)  # locked: an empty stand
    c = Canvas(14, 24)
    c.px = [row[:] for row in stand.px]
    c.rect(4, 2, 6, 6, 4).rect(3, 2, 8, 2, 5).rect(2, 3, 1, 3, 4).rect(11, 3, 1, 3, 4)
    c.rect(6, 8, 2, 3, 4).rect(4, 11, 6, 2, 5).rect(5, 4, 1, 3, 6)
    out["trophy_won"] = _prop(c, [*stone, "#d8a13c", "#ffd36b", "#fff6d0"], "#ffcf5e", 2.4, 0.15)
    return out
