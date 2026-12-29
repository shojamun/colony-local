"""The art contract: everything that decides how the floor looks, as plain, validated data.

Five slots, each of which management can replace:

    palette  named colours
    tiles    a 14x14 pixel floor tile per room, and the wall face
    props    pixel sprites for furniture and decor, with the light each one gives off
    decor    where props stand, ambient particles per room, darkness and room tints
    idle     what agents do when idle in each room, and how they use furniture at work

The renderer only ever reads this data; it never runs code from management or workers.
Agent code produces the data inside the sandbox, and it is checked here before it is used.
The defaults below are the system tier's art, used for any slot nobody has replaced.
"""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from colony.floor import drawn
from colony.floor.drawn import TILE_PX as TILE_PX
from colony.floor.layout import EXITS, ROOMS, STATIONS, fixtures, keep_clear, room_of, walk_grid
from colony.logs import EventLog
from colony.studio.pixels import luminance as luminance
from colony.studio.pixels import scatter as scatter

SLOTS = ("palette", "tiles", "props", "decor", "idle")
RoomName = Literal["workshop", "management", "system", "breakroom"]
Pose = Literal["stand", "sit", "read", "tinker", "stretch", "look", "sip", "pace"]
Effect = Literal["sparks", "scan", "pages", "steam", "glow", "none"]
Activity = Literal["thinking", "testing", "asking", "answering", "triaging", "rejected", "pausing"]
AmbientKind = Literal["motes", "embers", "drips", "sparks", "spores"]
Hex = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]
Colour = Annotated[str, StringConstraints(pattern=r"^(#[0-9a-fA-F]{6}|[a-z][a-z0-9_]{0,19})$")]
Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,19}$")]

PALETTE_KEYS = (
    "void",
    "floor",
    "floor_alt",
    "floor_edge",
    "wall",
    "wall_top",
    "wall_shadow",
    "trim",
    "light_warm",
    "light_cool",
    "glow",
    "accent",
    "panel",
    "text",
)
# The limits below are enforced here and quoted to the agents that draw (art_forms.rules):
# most rejected plans once broke a rule nobody had told them.
VOID_MAX, PANEL_MAX, FLOOR_MAX = 0.02, 0.05, 0.08  # luminance
LIGHT_MIN = 0.25  # luminance of light_warm, light_cool and glow
TEXT_CONTRAST = 7
MAX_PLACEMENTS, MAX_AMBIENT, MAX_PROPS, MAX_SPOTS, MAX_POSES = 60, 12, 24, 12, 8
STATION_PROPS = ("workbench", "test_bench", "desk", "inbox", "stove")


class _Data(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


class Sprite(_Data):
    ramp: list[Colour] = Field(min_length=1, max_length=8)
    rows: list[str] = Field(min_length=1, max_length=28)

    @model_validator(mode="after")
    def _shape(self) -> Sprite:
        width = len(self.rows[0])
        if not 1 <= width <= 28:
            raise ValueError("sprite rows must be 1-28 pixels wide")
        allowed = set(".") | {str(i) for i in range(len(self.ramp))}
        for row in self.rows:
            if len(row) != width:
                raise ValueError("every sprite row must be the same width")
            if bad := set(row) - allowed:
                raise ValueError(
                    f"sprite uses {sorted(bad)}; allowed: . and 0-{len(self.ramp) - 1}"
                )
        return self


class Palette(_Data):
    colors: dict[Name, Hex]

    @model_validator(mode="after")
    def _mood(self) -> Palette:
        c = self.colors
        if missing := [k for k in PALETTE_KEYS if k not in c]:
            raise ValueError(f"palette is missing {missing}")
        if luminance(c["void"]) > VOID_MAX:
            raise ValueError(f"void must be near black (luminance at most {VOID_MAX})")
        if contrast(c["text"], c["panel"]) < TEXT_CONTRAST:
            raise ValueError(f"text on panel needs a contrast ratio of at least {TEXT_CONTRAST}")
        for k in ("light_warm", "light_cool", "glow"):
            if luminance(c[k]) < LIGHT_MIN:
                raise ValueError(f"{k} must be bright (luminance at least {LIGHT_MIN})")
        if not luminance(c["wall_shadow"]) < luminance(c["wall"]) < luminance(c["wall_top"]):
            raise ValueError("walls must get lighter from wall_shadow to wall to wall_top")
        if luminance(c["panel"]) > PANEL_MAX:
            raise ValueError(
                f"panel must be dark (luminance at most {PANEL_MAX}): the whole UI is dark"
            )
        if luminance(c["floor"]) > FLOOR_MAX:
            raise ValueError(
                f"floor must stay dark (luminance at most {FLOOR_MAX}): light comes from lamps"
            )
        return self


class Tiles(_Data):
    floors: dict[RoomName, Sprite]
    wall: Sprite

    @model_validator(mode="after")
    def _size(self) -> Tiles:
        if set(self.floors) != set(ROOMS):
            raise ValueError(f"tiles need one floor per room: {sorted(ROOMS)}")
        for name, s in [*self.floors.items(), ("wall", self.wall)]:
            if len(s.rows) != TILE_PX or len(s.rows[0]) != TILE_PX:
                raise ValueError(f"tile {name} must be {TILE_PX}x{TILE_PX}")
            if len(set("".join(s.rows))) < 2:
                raise ValueError(
                    f"tile {name} is one flat colour: its rows use a single digit; "
                    "use at least two different digits (ramp indexes) to draw a pattern"
                )
        return self


class Light(_Data):
    color: Colour
    radius: float = Field(ge=0.5, le=7.0)  # tiles
    flicker: float = Field(default=0.0, ge=0.0, le=1.0)


class Prop(_Data):
    sprite: Sprite
    light: Light | None = None


class Props(_Data):
    props: dict[Name, Prop] = Field(max_length=MAX_PROPS)

    @model_validator(mode="after")
    def _stations(self) -> Props:
        if missing := [p for p in STATION_PROPS if p not in self.props]:
            raise ValueError(f"props must include the station furniture: missing {missing}")
        return self


class Placement(_Data):
    prop: Name
    x: int
    y: int


class Ambient(_Data):
    room: RoomName
    kind: AmbientKind
    rate: float = Field(ge=0.0, le=30.0)  # particles per second
    color: Colour
    speed: float = Field(ge=-2.0, le=2.0)  # tiles per second; negative rises
    life_s: float = Field(ge=0.3, le=10.0)


class Decor(_Data):
    placements: list[Placement] = Field(max_length=MAX_PLACEMENTS)
    ambient: list[Ambient] = Field(max_length=MAX_AMBIENT)
    darkness: float = Field(ge=0.3, le=0.95)  # how dark unlit areas are
    tint: dict[RoomName, Colour] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _fits(self) -> Decor:
        clear = keep_clear()
        seen: set[tuple[int, int]] = set()
        for p in self.placements:
            cell = (p.x, p.y)
            if room_of(*cell) is None:
                raise ValueError(f"{p.prop} at {cell} is not inside a room")
            if cell in clear:
                raise ValueError(f"{p.prop} at {cell} blocks a station, its furniture or a door")
            if cell in seen:
                raise ValueError(f"two props at {cell}")
            seen.add(cell)
        if stuck := unreachable(frozenset(seen)):
            raise ValueError(f"props cut off stations: {sorted(stuck)[:4]}")
        return self


class IdleBeat(_Data):
    room: RoomName
    spots: list[tuple[int, int]] = Field(min_length=1, max_length=MAX_SPOTS)
    poses: list[Pose] = Field(min_length=1, max_length=MAX_POSES)
    min_s: float = Field(ge=1.0, le=60.0)
    max_s: float = Field(ge=1.0, le=120.0)

    @model_validator(mode="after")
    def _sane(self) -> IdleBeat:
        if self.max_s < self.min_s:
            raise ValueError("max_s must be at least min_s")
        for s in self.spots:
            if room_of(*s) != self.room:
                raise ValueError(f"idle spot {s} is not in the {self.room}")
        return self


class Interaction(_Data):
    pose: Pose
    effect: Effect


class Idle(_Data):
    beats: list[IdleBeat] = Field(min_length=1, max_length=24)
    interactions: dict[Activity, Interaction]

    @model_validator(mode="after")
    def _every_room(self) -> Idle:
        if missing := set(ROOMS) - {b.room for b in self.beats}:
            raise ValueError(f"every room needs an idle beat: missing {sorted(missing)}")
        return self


MODELS: dict[str, type[_Data]] = {
    "palette": Palette,
    "tiles": Tiles,
    "props": Props,
    "decor": Decor,
    "idle": Idle,
}


def unreachable(blocked: frozenset[tuple[int, int]]) -> set[str]:
    """Stations that can't be reached from the workshop's first bench with `blocked` cells."""
    grid = walk_grid(blocked)
    start = STATIONS["workbench_1"]
    seen = {start}
    todo = deque([start])
    while todo:
        x, y = todo.popleft()
        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if grid[ny][nx] != "#" and (nx, ny) not in seen:
                seen.add((nx, ny))
                todo.append((nx, ny))
    ways_out = {f"door at {x},{y}": (x - (x == 30), y - (y == 16)) for x, y in EXITS}
    return {name for name, cell in {**STATIONS, **ways_out}.items() if cell not in seen}


class Art(_Data):
    palette: Palette
    tiles: Tiles
    props: Props
    decor: Decor
    idle: Idle

    @model_validator(mode="after")
    def _together(self) -> Art:
        """Checks that span slots: colour names exist, placed props exist, spots are free."""
        names = set(self.palette.colors)

        def colour(c: str, where: str) -> None:
            if not c.startswith("#") and c not in names:
                raise ValueError(f"{where} uses colour {c!r}, which the palette doesn't define")

        sprites = [(f"tile {k}", s) for k, s in self.tiles.floors.items()]
        sprites += [("wall", self.tiles.wall)]
        sprites += [(f"prop {k}", p.sprite) for k, p in self.props.props.items()]
        for where, s in sprites:
            for c in s.ramp:
                colour(c, where)
        for k, p in self.props.props.items():
            if p.light:
                colour(p.light.color, f"prop {k} light")
        for a in self.decor.ambient:
            colour(a.color, f"{a.room} {a.kind}")
        for room, c in self.decor.tint.items():
            colour(c, f"{room} tint")
        used = {(p.x, p.y) for p in self.decor.placements}
        for placed in self.decor.placements:
            if placed.prop not in self.props.props:
                raise ValueError(f"decor places {placed.prop!r}, which props doesn't define")
        solid = used | set(fixtures())
        for b in self.idle.beats:
            for spot in b.spots:
                if spot in solid:
                    raise ValueError(f"idle spot {spot} is on a prop")
        return self


# --- loading and saving ------------------------------------------------------------------------


def validate(slot: str, data: Any) -> _Data:
    """Check one slot on its own. Raises ValueError (pydantic's ValidationError is one)."""
    if slot not in MODELS:
        raise ValueError(f"unknown slot {slot!r}")
    return MODELS[slot].model_validate(data)


def combine(slots: dict[str, Any]) -> Art:
    """Defaults, with each given slot in its place. Raises if the result doesn't fit together."""
    base = default_art().model_dump()
    return Art.model_validate({**base, **slots})


def load(art_dir: Path, log: EventLog | None = None) -> Art:
    """The art in use: every adopted slot in `art_dir` that still fits, defaults for the rest."""
    adopted: dict[str, Any] = {}
    for slot in SLOTS:
        p = art_dir / f"{slot}.json"
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            combine({**adopted, slot: data})
        except (OSError, ValueError) as e:  # a slot that no longer fits is skipped, never served
            if log:
                log.emit("art.unfit", level="warn", slot=slot, error=str(e)[:300])
            continue
        adopted[slot] = data
    return combine(adopted)


def adopted_slots(art_dir: Path) -> list[str]:
    return [s for s in SLOTS if (art_dir / f"{s}.json").exists()]


# --- default art (system tier) -----------------------------------------------------------------


def default_palette() -> Palette:
    return Palette(
        colors={
            "void": "#06060b",
            "floor": "#1b1922",
            "floor_alt": "#25222e",
            "floor_edge": "#0f0e15",
            "wall": "#2c2637",
            "wall_top": "#4b405b",
            "wall_shadow": "#0d0b12",
            "trim": "#8a6a3c",
            "light_warm": "#ffb45e",
            "light_cool": "#5fe0ff",
            "glow": "#ff7b3a",
            "accent": "#b06dff",
            "panel": "#13111b",
            "text": "#f3ebd9",
            "wood": "#4a3424",
            "wood_dark": "#2e2018",
            "iron": "#3d3a48",
            "iron_light": "#6c6878",
            "moss": "#3f6b4a",
            "paper": "#d9cfb4",
            "red": "#c2413b",
        }
    )


def default_tiles() -> Tiles:
    return Tiles.model_validate(drawn.tiles())


def default_props() -> Props:
    return Props.model_validate(drawn.props())


def default_decor() -> Decor:
    place = [
        ("lamp", 1, 1),
        ("lamp", 14, 1),
        ("crate", 1, 7),
        ("barrel", 2, 7),
        ("pipes", 12, 1),
        ("barrel", 14, 7),
        ("crate", 13, 7),
        ("lamp", 8, 7),
        ("bookshelf", 17, 1),
        ("bookshelf", 20, 1),
        ("bookshelf", 29, 1),
        ("plant", 16, 7),
        ("lamp", 23, 3),
        ("plant", 29, 7),
        ("lamp", 18, 7),
        ("server", 1, 9),
        ("server", 2, 9),
        ("server", 13, 9),
        ("server", 14, 9),
        ("core", 8, 13),
        ("pipes", 5, 9),
        ("lamp", 1, 15),
        ("lamp", 14, 15),
        ("couch", 25, 14),
        ("plant", 29, 9),
        ("lamp", 16, 15),
        ("barrel", 29, 15),
        ("bookshelf", 18, 9),
        ("lamp", 27, 11),
    ]
    return Decor(
        placements=[Placement(prop=p, x=x, y=y) for p, x, y in place],
        ambient=[
            Ambient(room="workshop", kind="embers", rate=3.0, color="glow", speed=-0.6, life_s=2.2),
            Ambient(
                room="workshop", kind="motes", rate=2.0, color="light_warm", speed=-0.1, life_s=5.0
            ),
            Ambient(
                room="management", kind="motes", rate=3.0, color="paper", speed=-0.08, life_s=6.0
            ),
            Ambient(
                room="system", kind="spores", rate=4.0, color="light_cool", speed=-0.2, life_s=4.0
            ),
            Ambient(room="system", kind="drips", rate=0.8, color="#7fd6e8", speed=1.6, life_s=1.0),
            Ambient(
                room="breakroom",
                kind="embers",
                rate=1.5,
                color="light_warm",
                speed=-0.5,
                life_s=2.5,
            ),
            Ambient(
                room="breakroom", kind="motes", rate=1.5, color="#c9b7ff", speed=-0.1, life_s=5.0
            ),
        ],
        darkness=0.88,
        tint={
            "workshop": "#120a06",
            "management": "#0e0a10",
            "system": "#030d12",
            "breakroom": "#0c0712",
        },
    )


def default_idle() -> Idle:
    return Idle(
        beats=[
            IdleBeat(
                room="workshop",
                spots=[(5, 7), (10, 6), (12, 4), (6, 4), (3, 7)],
                poses=["tinker", "look", "stretch", "stand"],
                min_s=3,
                max_s=8,
            ),
            IdleBeat(
                room="management",
                spots=[(17, 2), (22, 2), (28, 2), (24, 6), (20, 5)],
                poses=["read", "look", "pace", "stand"],
                min_s=4,
                max_s=10,
            ),
            IdleBeat(
                room="system",
                spots=[(2, 10), (13, 10), (8, 14), (6, 12), (10, 14)],
                poses=["look", "tinker", "stand"],
                min_s=3,
                max_s=9,
            ),
            IdleBeat(
                room="breakroom",
                spots=[(25, 13), (27, 13), (22, 12), (19, 10), (21, 14)],
                poses=["sit", "sip", "stretch", "read"],
                min_s=5,
                max_s=12,
            ),
        ],
        interactions={
            "thinking": Interaction(pose="tinker", effect="sparks"),
            "testing": Interaction(pose="look", effect="scan"),
            "asking": Interaction(pose="look", effect="glow"),
            "answering": Interaction(pose="read", effect="pages"),
            "triaging": Interaction(pose="read", effect="pages"),
            "rejected": Interaction(pose="stand", effect="steam"),
            "pausing": Interaction(pose="sit", effect="none"),
        },
    )


def default_art() -> Art:
    return Art(
        palette=default_palette(),
        tiles=default_tiles(),
        props=default_props(),
        decor=default_decor(),
        idle=default_idle(),
    )


# --- numbers for the art critic ----------------------------------------------------------------


def _hsv(hex_colour: str) -> tuple[float, float, float]:
    r, g, b = (int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5))
    hi, lo = max(r, g, b), min(r, g, b)
    if hi == lo:
        return 0.0, 0.0, hi
    d = hi - lo
    h = ((g - b) / d % 6) if hi == r else ((b - r) / d + 2) if hi == g else ((r - g) / d + 4)
    return h * 60, d / hi, hi


def metrics(art: Art) -> dict[str, Any]:
    """Objective facts about the art, for a critic that can't see pictures."""
    c = art.palette.colors
    lit = [p for p in art.props.props.values() if p.light]
    per_room: dict[str, int] = dict.fromkeys(ROOMS, 0)
    for p in art.decor.placements:
        per_room[room_of(p.x, p.y) or "?"] += 1
    lights_room: dict[str, int] = dict.fromkeys(ROOMS, 0)
    for p in art.decor.placements:
        if art.props.props[p.prop].light:
            lights_room[room_of(p.x, p.y) or "?"] += 1

    def detail(s: Sprite) -> float:
        cells = "".join(s.rows)
        return round(len(set(cells)) / max(1, len(s.ramp)), 2)

    return {
        "palette": {
            "void_luminance": round(luminance(c["void"]), 4),
            "text_contrast": round(contrast(c["text"], c["panel"]), 1),
            "warm_vs_floor_contrast": round(contrast(c["light_warm"], c["floor"]), 1),
            "colours": len(c),
            "grey_colours": sum(1 for v in c.values() if _hsv(v)[1] < 0.08),
            "mean_saturation": round(sum(_hsv(v)[1] for v in c.values()) / len(c), 2),
            "hue_families": len({int(_hsv(v)[0] // 30) for v in c.values() if _hsv(v)[1] >= 0.2}),
        },
        "tiles": {k: {"ramp_used": detail(s)} for k, s in art.tiles.floors.items()},
        "props": {"count": len(art.props.props), "lit": len(lit)},
        "decor": {
            "props_per_room": per_room,
            "lights_per_room": lights_room,
            "ambient": [f"{a.room}:{a.kind}" for a in art.decor.ambient],
            "darkness": art.decor.darkness,
        },
        "idle": {
            "beats": len(art.idle.beats),
            "poses": sorted({p for b in art.idle.beats for p in b.poses}),
            "effects": sorted({i.effect for i in art.idle.interactions.values()}),
        },
    }
