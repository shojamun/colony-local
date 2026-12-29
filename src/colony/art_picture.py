"""Pictures of the art, for the agents that judge it: the floor, and versions side by side.

Judging pairs of drawings, the model picked the better one 40 of 46 times with a picture and 33
of 46 from the data; on scrambled drawings the data was no better than a coin (10 of 20).
"""

from __future__ import annotations

from colony.floor import art
from colony.floor.layout import GRID, ROOM_SIZE, ROOMS, H, W, fixtures, room_of
from colony.studio import pixels
from colony.studio.pictures import BACK, RGB, Image, one, png, put, side_by_side, stacked, zoom

T = art.TILE_PX


def _rgb(a: art.Art, colour: str) -> RGB:
    return pixels.rgb(a.palette.colors.get(colour, colour))


def _floor(a: art.Art) -> Image:
    """The whole floor with its furniture, lit about as the dashboard lights it."""
    im: Image = [[BACK] * (W * T) for _ in range(H * T)]
    for y, line in enumerate(GRID):
        for x, ch in enumerate(line):
            room = room_of(x, y)
            tile = a.tiles.wall if ch == "#" or room is None else a.tiles.floors[room]  # type: ignore[index]
            put(im, a.palette.colors, tile, x * T, y * T)

    standing = [(y, x, kind) for (x, y), kind in fixtures().items()]
    standing += [(p.y, p.x, p.prop) for p in a.decor.placements]

    lights: list[tuple[float, float, float, RGB]] = []
    sparks: list[tuple[int, int, RGB]] = []

    _process_standing_objects(im, a, standing, lights)
    _process_ambient_particles(a, sparks)

    _apply_lighting(im, a, lights)

    for x, y, dot in sparks:  # they glow: drawn over the darkness
        for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1)):
            im[y + dy][x + dx] = dot
    return im


def _process_standing_objects(
    im: Image,
    a: art.Art,
    standing: list[tuple[int, int, str]],
    lights: list[tuple[float, float, float, RGB]],
) -> None:
    for y, x, name in sorted(standing):
        prop = a.props.props[name]
        w, h = len(prop.sprite.rows[0]), len(prop.sprite.rows)
        put(im, a.palette.colors, prop.sprite, x * T + (T - w) // 2, (y + 1) * T - h)
        if prop.light:
            colour = _rgb(a, prop.light.color)
            lights.append((x * T + T / 2, (y + 1) * T - h / 2, prop.light.radius * T, colour))


def _process_ambient_particles(a: art.Art, sparks: list[tuple[int, int, RGB]]) -> None:
    for amb in a.decor.ambient:  # particles in the air, as many as drift there at once
        x0, y0 = ROOMS[amb.room]
        w, h = ROOM_SIZE[0] * T, ROOM_SIZE[1] * T
        dot = _rgb(a, amb.color)
        for i in range(round(amb.rate * amb.life_s)):
            seed = sum(map(ord, amb.kind))
            x = x0 * T + art.scatter(i, seed, 1) * (w - 2) // 1000
            y = y0 * T + art.scatter(i, seed, 2) * (h - 2) // 1000
            sparks.append((x, y, dot))


def _apply_lighting(im: Image, a: art.Art, lights: list[tuple[float, float, float, RGB]]) -> None:
    half = T // 2
    for by in range(0, H * T, half):
        for bx in range(0, W * T, half):
            glow = [1 - a.decor.darkness] * 3
            for lx, ly, radius, colour in lights:
                d = ((bx + half / 2 - lx) ** 2 + (by + half / 2 - ly) ** 2) ** 0.5
                if d < radius * 1.5:
                    for i in range(3):
                        glow[i] += (1 - d / (radius * 1.5)) * (0.4 + 0.6 * colour[i] / 255)
            r, g, b = (min(1.25, v) for v in glow)
            for y in range(by, by + half):
                row = im[y]
                for x in range(bx, bx + half):
                    p = row[x]
                    row[x] = (
                        min(255, int(p[0] * r)),
                        min(255, int(p[1] * g)),
                        min(255, int(p[2] * b)),
                    )


def _swatches(a: art.Art) -> Image:
    """Every colour of the palette as a box, under the floor it colours."""
    wide = W * T // len(a.palette.colors)
    strip = [_rgb(a, c) for c in a.palette.colors for _ in range(wide)]
    strip += [BACK] * (W * T - len(strip))
    return [*_floor(a), *([BACK] * (W * T) for _ in range(6)), *(list(strip) for _ in range(T))]


def floor(a: art.Art) -> bytes:
    return png(zoom(_floor(a), 2))


def _tile(a: art.Art, s: art.Sprite, size: int = 8) -> Image:
    return one(a.palette.colors, s, size, 3)


def _prop(a: art.Art, s: art.Sprite, size: int = 10) -> Image:
    return one(a.palette.colors, s, size)


def around(slot: str, a: art.Art, but: set[str]) -> Image:
    """The rest of the set a tile or prop belongs to, small."""
    if slot == "tiles":
        tiles = {**{str(k): v for k, v in a.tiles.floors.items()}, "wall": a.tiles.wall}
        return side_by_side([_tile(a, s, 3) for n, s in tiles.items() if n not in but])
    props = [p.sprite for n, p in a.props.props.items() if n not in but]
    return side_by_side([_prop(a, s, 3) for s in props])


def compare(
    slot: str, a: art.Art, b: art.Art, names: tuple[str, str] = ("in use", "candidate")
) -> tuple[bytes, str] | None:
    """What differs as one picture, and what it shows; None when there is nothing to see."""
    if slot in ("palette", "decor"):
        draw = _swatches if slot == "palette" else _floor
        below = ", with its colours below" if slot == "palette" else ""
        return png(side_by_side([draw(a), draw(b)])), (
            f"the whole floor{below}: {names[0]} on the left, {names[1]} on the right"
        )
    images: list[Image] = []
    said: list[str] = []
    changed: set[str] = set()
    if slot == "tiles":
        pairs = [(str(r), a.tiles.floors[r], s) for r, s in b.tiles.floors.items()]
        for name, old, new in [*pairs, ("wall", a.tiles.wall, b.tiles.wall)]:
            if old != new:
                changed.add(name)
                images += [_tile(a, old), _tile(b, new)]
                said += [f"{name} tile ({who})" for who in names]
    elif slot == "props":
        for name in dict.fromkeys([*a.props.props, *b.props.props]):
            both = a.props.props.get(name), b.props.props.get(name)
            if both[0] == both[1]:
                continue
            changed.add(name)
            for owner, prop, who in zip((a, b), both, names, strict=True):
                if prop:
                    images.append(_prop(owner, prop.sprite))
                    said.append(f"{name} ({who}{'' if all(both) else ', which alone has it'})")
    if not images:
        return None
    whole = stacked([side_by_side(images), around(slot, a, changed)])
    return png(whole), (
        f"in the top row, from left to right: {'; '.join(said)}. Below, small: the rest of the set"
    )
