"""Reads small PNG pixel art and turns it into sprites, in plain Python.

Pillow would do the reading, but its unsigned binaries are blocked on this PC (Smart App
Control). Files come from the web, so sizes are checked before anything is unpacked.
"""

from __future__ import annotations

import colorsys
import struct
import zlib
from collections import Counter
from dataclasses import dataclass
from typing import Any

RGBA = tuple[int, int, int, int]
Pixels = list[list[RGBA]]
MAX_PIXELS = 512 * 512
CLEAR: RGBA = (0, 0, 0, 0)
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}  # by PNG colour type


def read_png(data: bytes, most: int = MAX_PIXELS) -> Pixels:
    """The picture's rows. ValueError when it isn't a small, plain PNG."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    chunks: dict[bytes, bytes] = {}
    at = 8
    while at + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[at : at + 8])
        chunks[kind] = chunks.get(kind, b"") + data[at + 8 : at + 8 + size]
        at += size + 12
    if len(chunks.get(b"IHDR", b"")) != 13:
        raise ValueError("the PNG has no header")
    w, h, depth, colour, _, _, interlaced = struct.unpack(">IIBBBBB", chunks[b"IHDR"])
    if not 0 < w * h <= most:
        raise ValueError(f"{w}x{h} pixels is too big")
    if colour not in _CHANNELS or interlaced or depth == 16 or (depth < 8 and colour not in (0, 3)):
        raise ValueError("a kind of PNG this can't read")
    n = _CHANNELS[colour]
    stride = (w * n * depth + 7) // 8
    need = (stride + 1) * h
    try:
        raw = zlib.decompressobj().decompress(chunks.get(b"IDAT", b""), need)
    except zlib.error as e:
        raise ValueError("the PNG is damaged") from e
    if len(raw) < need:
        raise ValueError("the PNG is cut off")
    plte, trns = chunks.get(b"PLTE", b""), chunks.get(b"tRNS", b"")
    top = (1 << depth) - 1

    def colour_of(v: list[int]) -> RGBA:
        if colour == 3:
            i = v[0]
            if 3 * i + 3 > len(plte):
                raise ValueError("the PNG uses a colour it doesn't have")
            return plte[3 * i], plte[3 * i + 1], plte[3 * i + 2], trns[i] if i < len(trns) else 255
        if colour in (0, 4):
            grey = v[0] * 255 // top
            key = len(trns) == 2 and struct.unpack(">H", trns)[0] == v[0]
            return grey, grey, grey, v[1] if colour == 4 else 0 if key else 255
        if colour == 2:
            key = len(trns) == 6 and list(struct.unpack(">HHH", trns)) == v
            return v[0], v[1], v[2], 0 if key else 255
        return v[0], v[1], v[2], v[3]

    out: Pixels = []
    before = bytearray(stride)
    for y in range(h):
        line = raw[y * (stride + 1) : (y + 1) * (stride + 1)]
        row = _unfilter(line[0], bytearray(line[1:]), before, max(1, n * depth // 8))
        if depth == 8:
            values = list(row)
        else:
            values = [
                row[x * depth // 8] >> (8 - depth - x * depth % 8) & top for x in range(w * n)
            ]
        out.append([colour_of(values[x * n : x * n + n]) for x in range(w)])
        before = row
    return out


def _unfilter(kind: int, row: bytearray, up: bytearray, step: int) -> bytearray:
    if kind > 4:
        raise ValueError("the PNG is damaged")
    for i in range(len(row)):
        a = row[i - step] if i >= step else 0
        b, c = up[i], up[i - step] if i >= step else 0
        if kind == 4:
            p = a + b - c
            guess = min((abs(p - a), 0, a), (abs(p - b), 1, b), (abs(p - c), 2, c))[2]
        else:
            guess = (0, a, b, (a + b) // 2)[kind]
        row[i] = (row[i] + guess) & 255
    return row


def cut_out(px: Pixels, backdrop: str) -> Pixels:
    """Without its plain backdrop, a colour like #008a76."""
    r, g, b = (int(backdrop[i : i + 2], 16) for i in (1, 3, 5))
    return [[CLEAR if p[:3] == (r, g, b) else p for p in row] for row in px]


def trim(px: Pixels) -> Pixels:
    """Without the empty border around the drawing."""
    ys = [y for y, row in enumerate(px) if any(p[3] >= 128 for p in row)]
    if not ys:
        raise ValueError("the picture is empty")
    xs = [x for x in range(len(px[0])) if any(row[x][3] >= 128 for row in px)]
    return [row[xs[0] : xs[-1] + 1] for row in px[ys[0] : ys[-1] + 1]]


def resize(px: Pixels, w: int, h: int) -> Pixels:
    """Each new pixel is the commonest colour in the area it covers: averaging would blur."""
    old_h, old_w = len(px), len(px[0])
    out: Pixels = []
    for y in range(h):
        ys = range(y * old_h // h, max(y * old_h // h + 1, -(-(y + 1) * old_h // h)))
        line: list[RGBA] = []
        for x in range(w):
            xs = range(x * old_w // w, max(x * old_w // w + 1, -(-(x + 1) * old_w // w)))
            seen = Counter(px[j][i] if px[j][i][3] >= 128 else CLEAR for j in ys for i in xs)
            line.append(seen.most_common(1)[0][0])
        out.append(line)
    return out


def _apart(a: RGBA, b: RGBA) -> int:
    return 2 * (a[0] - b[0]) ** 2 + 4 * (a[1] - b[1]) ** 2 + 3 * (a[2] - b[2]) ** 2


def fewer_colours(px: Pixels, most: int) -> tuple[list[RGBA], list[str]]:
    """(at most `most` colours, rows of their indexes): the closest pair is merged until few
    enough are left, so a small bright detail survives beside many shades of grey."""
    count = Counter(p for row in px for p in row if p[3] >= 128)
    joined: dict[RGBA, RGBA] = {}
    while len(count) > most:
        colours = sorted(count)
        _, a, b = min(
            (_apart(a, b) * min(count[a], count[b]), a, b)
            for i, a in enumerate(colours)
            for b in colours[i + 1 :]
        )
        keep, drop = (a, b) if count[a] >= count[b] else (b, a)
        count[keep] += count.pop(drop)
        joined[drop] = keep
    ramp = [c for c, _ in count.most_common()]

    def index(p: RGBA) -> str:
        if p[3] < 128:
            return "."
        while p in joined:
            p = joined[p]
        return str(ramp.index(p))

    return ramp, ["".join(index(p) for p in row) for row in px]


# --- sprites ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Sprite:
    """Rows of digits, each an index into `ramp`; a dot is see-through. A colour is a hex code
    or a name the client's palette has."""

    ramp: list[str]
    rows: list[str]

    @property
    def size(self) -> tuple[int, int]:
        return len(self.rows[0]), len(self.rows)


MOST_COLOURS = 8  # in one sprite


def luminance(hex_colour: str) -> float:
    """WCAG relative luminance, 0 (black) to 1 (white)."""
    out = []
    for i in (1, 3, 5):
        c = int(hex_colour[i : i + 2], 16) / 255
        out.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = out
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def scatter(x: int, y: int, seed: int) -> int:
    """0-999, the same every time: texture without randomness."""
    h = (x * 374761393 + y * 668265263 + seed * 2147483647) & 0xFFFFFFFF
    h = (h ^ (h >> 13)) * 1274126177 & 0xFFFFFFFF
    return (h ^ (h >> 16)) % 1000


def rgb(colour: str) -> tuple[int, int, int]:
    return int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16)


def to_hex(c: RGBA) -> str:
    return f"#{c[0]:02x}{c[1]:02x}{c[2]:02x}"


def towards(colour: str, palette: dict[str, str], light: float = 1.0) -> str:
    """The colour halfway to the palette's nearest, and `light` times as bright: it sits with
    the rest without losing its shading, as swapping it for the nearest one would."""
    r, g, b = rgb(colour)
    options = [rgb(v) for v in palette.values()] or [(r, g, b)]
    near = min(options, key=lambda o: _apart((r, g, b, 255), (o[0], o[1], o[2], 255)))
    mixed = [min(255, round((a + n) / 2 * light)) for a, n in zip((r, g, b), near, strict=True)]
    return to_hex((mixed[0], mixed[1], mixed[2], 255))


# hue in degrees, from and up to
_HUES = {"red": (-20, 15), "orange": (15, 40), "yellow": (40, 70), "green": (70, 172)}
_HUES |= {"blue": (172, 260), "purple": (260, 310), "pink": (310, 340)}
# what a repainted part gets: hue, saturation, and the lightness of its darkest and lightest shade
_PAINTS = {
    "red": (358, 0.8, 0.22, 0.68),
    "orange": (26, 0.9, 0.3, 0.72),
    "yellow": (47, 0.9, 0.36, 0.78),
    "green": (125, 0.6, 0.2, 0.68),
    "blue": (215, 0.75, 0.24, 0.72),
    "purple": (278, 0.55, 0.24, 0.72),
    "pink": (330, 0.75, 0.45, 0.85),
    "brown": (26, 0.45, 0.17, 0.55),
    "grey": (220, 0.06, 0.25, 0.75),
    "white": (220, 0.1, 0.68, 0.98),
    "black": (220, 0.08, 0.04, 0.18),
}
PAINTS = tuple(_PAINTS)
ALL = "all of it"


def called(c: tuple[int, ...]) -> str:
    """What people would call the colour. Brown is a dull or dark orange, and the dark purplish
    outline many sprites have counts as black."""
    h, light, s = colorsys.rgb_to_hls(*(v / 255 for v in c[:3]))
    h *= 360
    vivid = (max(c[:3]) - min(c[:3])) / 255
    if light < 0.07 or (light < 0.25 and vivid < 0.15):
        return "black"
    if light > 0.93 or (vivid < 0.12 and light > 0.8):
        return "white"
    if vivid < (0.1 if light < 0.4 else 0.2):
        return "grey"
    if 8 <= h <= 48 and light < 0.62 and s < 0.8:
        return "brown"
    h = h - 360 if h >= 340 else h
    return next(name for name, (a, b) in _HUES.items() if a <= h < b)


# shades that pass for the colour: gold is yellow with orange and brown in it
_NEAR = {"yellow": {"orange", "brown"}, "orange": {"brown"}, "brown": {"orange"}, "red": {"pink"}}
_NEAR |= {"pink": {"red", "purple"}, "purple": {"pink"}, "white": {"grey"}, "grey": {"white"}}


def share(s: Sprite, palette: dict[str, str], colour: str) -> float:
    """How much of the sprite has that colour, leaving out the outline."""
    names = [called(rgb(palette.get(c, c))) for c in s.ramp]
    seen = Counter(names[int(c)] for row in s.rows for c in row if c != ".")
    if colour != "black":
        del seen["black"]
    good = sum(seen[c] for c in {colour, *_NEAR.get(colour, ())})
    return good / max(1, seen.total())


def repainted(s: Sprite, part: str, paint: str) -> Sprite:
    """With everything of one colour in another, keeping its light and shade: all but the outline
    if the part is ALL. When there is nothing of the colour named, the commonest one is meant."""
    seen = [colorsys.rgb_to_hls(*(v / 255 for v in rgb(c))) for c in s.ramp]
    names = [called(rgb(c)) for c in s.ramp]
    area = Counter("".join(s.rows).replace(".", ""))
    if part == ALL:
        names = [n if n == "black" else ALL for n in names]
    if part not in names:
        most = Counter[str]()
        for i, n in enumerate(names):
            most[n] += area[str(i)] if n != "black" else 0
        part = most.most_common(1)[0][0]
    mine = {i for i, n in enumerate(names) if n == part}
    main = max(mine, key=lambda i: area[str(i)])
    if part not in ("black", "white", "grey", ALL):  # its lights and darks may go by another name
        near = [abs((h - seen[main][0] + 0.5) % 1 - 0.5) * 360 for h, _, _ in seen]
        plain = ("black", "white", "grey")
        mine |= {i for i, n in enumerate(names) if n not in plain and near[i] <= 14}
    hue, full, dark, bright = _PAINTS[paint]
    ramp = list(s.ramp)
    for i in mine:  # the main shade gets the middle, the others stay as far from it as they were
        light = (dark + bright) / 2 + seen[i][1] - seen[main][1]
        r, g, b = colorsys.hls_to_rgb(hue / 360, min(bright, max(dark, light)), full)
        ramp[i] = to_hex((round(r * 255), round(g * 255), round(b * 255), 255))
    return Sprite(ramp, s.rows)


def paint(
    w: int,
    h: int,
    steps: list[dict[str, Any]],
    ground: str | list[str],
    colours: int,
    first: int = 0,
) -> list[str]:
    """Rows with the steps painted on `ground`: one character, or rows of them to paint over.
    The steps' colours count from `first`."""
    px = [[ground] * w for _ in range(h)] if isinstance(ground, str) else [*map(list, ground)]
    # A box over everything is the ground, wherever it comes: painted last it hid the drawing.
    whole = [s for s in steps if s["op"] == "rect" and s["w"] >= w and s["h"] >= h]
    for s in [*whole[:1], *(s for s in steps if s not in whole)]:
        x0, y0 = s["x"], s["y"]
        x1, y1 = min(w, x0 + s["w"]), min(h, y0 + s["h"])
        c = first + min(s["color"], colours - 1)
        for y in range(y0, y1):
            for x in range(x0, x1):
                inside = x0 < x < x1 - 1 and y0 < y < y1 - 1
                if s["op"] == "outline" and inside:
                    continue
                if s["op"] == "speckle" and scatter(x, y, c) >= 150:
                    continue
                px[y][x] = str(c)
    return ["".join(row) for row in px]


def make_room(s: Sprite, most: int, palette: dict[str, str]) -> Sprite:
    """`s` in at most `most` colours: the ones it uses least become their nearest."""
    count = Counter("".join(s.rows).replace(".", ""))
    keep = [int(i) for i, _ in count.most_common(most)]
    seen: list[RGBA] = [(*rgb(palette.get(c, c)), 255) for c in s.ramp]
    near = [min(keep, key=lambda k: _apart(seen[k], seen[i])) for i in range(len(s.ramp))]
    swap = {str(i): str(keep.index(k)) for i, k in enumerate(near)}
    return Sprite([s.ramp[i] for i in keep], ["".join(swap.get(c, c) for c in r) for r in s.rows])


def write_png(px: Pixels) -> bytes:
    """A PNG, with see-through pixels if there are any."""
    n = 3 if all(p[3] == 255 for row in px for p in row) else 4

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + crc

    raw = b"".join(b"\0" + bytes(v for p in row for v in p[:n]) for row in px)
    head = struct.pack(">IIBBBBB", len(px[0]), len(px), 8, 2 if n == 3 else 6, 0, 0, 0)
    parts = [(b"IHDR", head), (b"IDAT", zlib.compress(raw)), (b"IEND", b"")]
    return b"\x89PNG\r\n\x1a\n" + b"".join(chunk(k, d) for k, d in parts)


def enlarge(px: Pixels, k: int) -> Pixels:
    return [[p for p in row for _ in range(k)] for row in px for _ in range(k)]


def filling(px: Pixels, w: int, h: int) -> Pixels:
    """On a see-through canvas of exactly that size: as large as whole pixels allow, centred."""
    px = enlarge(px, max(1, min(w // len(px[0]), h // len(px))))
    left, top = (w - len(px[0])) // 2, (h - len(px)) // 2
    out = [[CLEAR] * w for _ in range(h)]
    for y, row in enumerate(px):
        out[top + y][left : left + len(row)] = row
    return out


def drawn(s: Sprite, palette: dict[str, str]) -> Pixels:
    ramp: list[RGBA] = [(*rgb(palette.get(c, c)), 255) for c in s.ramp]
    return [[CLEAR if c == "." else ramp[int(c)] for c in row] for row in s.rows]
