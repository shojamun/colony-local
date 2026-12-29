"""Pictures for whoever has to judge or choose: a PNG in plain Python, no dependencies."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from colony.studio import pixels

RGB = tuple[int, int, int]
Image = list[list[RGB]]
GAP = 20
BACK: RGB = (24, 22, 32)


class Drawn(Protocol):
    """Any sprite: the studio's, or a client's own kind."""

    @property
    def ramp(self) -> list[str]: ...
    @property
    def rows(self) -> list[str]: ...


def put(im: Image, palette: Mapping[str, str], s: Drawn, x0: int, y0: int) -> None:
    ramp = [pixels.rgb(palette.get(c, c)) for c in s.ramp]
    for dy, row in enumerate(s.rows):
        for dx, ch in enumerate(row):
            x, y = x0 + dx, y0 + dy
            if ch != "." and 0 <= y < len(im) and 0 <= x < len(im[0]):
                im[y][x] = ramp[int(ch)]


def zoom(im: Image, k: int) -> Image:
    return [[p for p in row for _ in range(k)] for row in im for _ in range(k)]


def one(palette: Mapping[str, str], s: Drawn, size: int = 10, times: int = 1) -> Image:
    """A sprite on a dark ground, `times` by `times` of it for a tile."""
    w, h = len(s.rows[0]), len(s.rows)
    im: Image = [[BACK] * (w * times) for _ in range(h * times)]
    for i in range(times * times):
        put(im, palette, s, i % times * w, i // times * h)
    return zoom(im, size)


def side_by_side(images: list[Image]) -> Image:
    """Next to each other on a dark ground, standing on the same line."""
    height = max(map(len, images))
    out: Image = [[] for _ in range(height + 2 * GAP)]
    for im in images:
        top = GAP + height - len(im)
        for y, row in enumerate(out):
            inside = top <= y < top + len(im)
            row += [BACK] * GAP + (im[y - top] if inside else [BACK] * len(im[0])) + [BACK] * GAP
    return out


def stacked(images: list[Image]) -> Image:
    wide = max(len(im[0]) for im in images)
    return [row + [BACK] * (wide - len(row)) for im in images for row in im]


def png(im: Image) -> bytes:
    return pixels.write_png([[(*p, 255) for p in row] for row in im])


_DIGITS = [
    "75557",
    "26227",
    "71747",
    "71717",
    "55711",
    "74717",
    "74757",
    "71111",
    "75757",
    "75717",
]  # 3x5 pixels


def _label(im: Image, n: int, x0: int, y0: int) -> None:
    for k, digit in enumerate(str(n)):
        for y, bits in enumerate(_DIGITS[int(digit)]):
            for x in range(3):
                if int(bits) >> (2 - x) & 1:
                    for dy in range(3):
                        for dx in range(3):
                            im[y0 + 3 * y + dy][x0 + 12 * k + 3 * x + dx] = (255, 255, 255)


def sheet(palette: Mapping[str, str], sprites: list[pixels.Sprite], tiled: bool) -> bytes:
    """Sprites to choose from, numbered from 1, four in a row; tiles as the floor they make."""
    times, across = 2 if tiled else 1, 4
    side = times * max(max(s.size) for s in sprites)
    big = max(1, 112 // side)
    cell = side * big + 40
    im: Image = [[BACK] * (cell * across) for _ in range(cell * -(-len(sprites) // across))]
    for n, s in enumerate(sprites):
        x0, y0 = n % across * cell, n // across * cell
        _label(im, n + 1, x0 + 6, y0 + 8)
        for y, row in enumerate(one(palette, s, big, times)):
            im[y0 + 30 + y][x0 + 34 : x0 + 34 + len(row)] = row
    return png(im)
