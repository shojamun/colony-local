"""The forms workers fill in to make art: per slot, the rules, the reply's JSON schema, and the
step from a filled-in form to art data.

A form can only say things that make sense: colours the palette has, cells that are free,
drawing steps instead of rows of digits. Writing the data as Python, local models typed
14-character rows by hand and picked cells from a list of coordinates: 2 of 72 plans for
tiles, props and decor passed the gate. With forms, 22 of 25 passed at the first try.

`rules` quotes the numbers the gate enforces, from the same constants and the art in use.
"""

from __future__ import annotations

from typing import Any, get_args

from colony.floor import art
from colony.floor.layout import ROOM_SIZE, ROOMS, fixtures, keep_clear, room_of
from colony.quality import (
    KEEP_DRAWING,
    MORE_GREYS,
    SATURATION_DROP,
    TILE_LIGHT,
    palette_stats,
    sprite_look,
    texture_needed,
)
from colony.studio.desk import HEX, Schema, compact, form, listed, text, whole
from colony.studio.pixels import Sprite, paint
from colony.studio.team import CHANGES as BY_TOOL
from colony.studio.team import HOW_TO_DRAW, SHAPES, drawing

PER_ROOM = 10  # most props placed in one room


# --- what may be used -------------------------------------------------------------------------


def free_cells(slot: str, room: str, current: art.Art) -> list[str]:
    """Cells of `room` the slot may use: decor stays off idle spots, and idle spots off props."""
    if slot == "decor":
        taken = keep_clear() | {s for b in current.idle.beats for s in b.spots}
    else:
        taken = frozenset(fixtures()) | {(p.x, p.y) for p in current.decor.placements}
    x0, y0 = ROOMS[room]
    w, h = ROOM_SIZE
    cells = [(x, y) for y in range(y0, y0 + h) for x in range(x0, x0 + w)]
    return [f"{x},{y}" for x, y in cells if (x, y) not in taken]


def _tiles(current: art.Art) -> dict[str, art.Sprite]:
    return {**{str(k): v for k, v in current.tiles.floors.items()}, "wall": current.tiles.wall}


# --- the rules, in words ----------------------------------------------------------------------


def rules(slot: str, current: art.Art) -> str:
    """Everything the gate checks for this slot, with the art in use."""
    colors = current.palette.colors
    names = "Palette: " + ", ".join(f"{k} {v}" for k, v in colors.items()) + ".\n"
    if slot == "palette":
        p = palette_stats(colors)
        return (
            f"Luminance (0 black, 1 white): void at most {art.VOID_MAX}, panel at most "
            f"{art.PANEL_MAX}, floor at most {art.FLOOR_MAX}; light_warm, light_cool and glow at "
            f"least {art.LIGHT_MIN}. wall_shadow is darker than wall, wall darker than wall_top. "
            f"text on panel has a contrast of at least {art.TEXT_CONTRAST}.\n"
            f"Not worse than now: mean saturation at least "
            f"{p['saturation'] - SATURATION_DROP:.2f}, at least {p['hues']:.0f} hue families, at "
            f"most {p['greys'] + MORE_GREYS:.0f} greys.\nIn use now: {compact(colors)}"
        )
    if slot == "tiles":
        needs = []
        for name, s in _tiles(current).items():
            shades, least = texture_needed(s)
            needs.append(f"{name}: at least {shades} colours and {least} different rows + columns")
        return (
            names + f"A tile is {art.TILE_PX}x{art.TILE_PX} pixels and repeats across the floor, "
            "so its edges must meet.\nNot flatter than now. " + "; ".join(needs) + ". Stripes "
            "alone are too flat: detail must run both ways.\nA floor stays dark, mean luminance at "
            f"most {TILE_LIGHT}: light colours for small details only.\nColours in use: "
            + compact({k: s.ramp for k, s in _tiles(current).items()})
        )
    if slot == "props":
        shown = {}
        for name, prop in current.props.props.items():
            px = prop.sprite.rows
            inks, fill = sprite_look(prop.sprite)
            light = f", light {prop.light.color} {prop.light.radius:g}" if prop.light else ""
            shown[name] = f"{len(px[0])}x{len(px)}, {inks} colours, {fill:.0%} filled{light}"
        return (
            names + "A prop stands on its bottom edge and "
            f"may be taller than its tile. A redrawn prop keeps at least {KEEP_DRAWING:.0%} of its "
            f"colours and of its filled area.\nProps in use: {compact(shown)}"
        )
    if slot == "decor":
        d = current.decor
        glow = {k: p.light.radius if p.light else 0 for k, p in current.props.props.items()}
        placed = {
            r: [f"{p.prop} {p.x},{p.y}" for p in d.placements if room_of(p.x, p.y) == r]
            for r in ROOMS
        }
        return (
            names + "One prop per cell. Leave gaps between props, so nobody is walled in. A few "
            "props per room, grouped for a purpose. Every room that has a light keeps one. At "
            f"least {len(d.ambient)} ambient effects, at most {art.MAX_AMBIENT}.\n"
            f"Props and their light radius: {compact(glow)}\nIn use now: "
            + compact({**d.model_dump(), "placements": placed})
        )
    poses = {p for b in current.idle.beats for p in b.poses}
    return (
        "max_s is at least min_s. Every room needs a beat. Use at least "
        f"{len(poses)} different poses over all beats.\n"
        f"In use now: {compact(current.idle.model_dump())}"
    )


HOW = {
    "palette": "Give every colour.",
    "tiles": "Redraw the tile. It starts filled with colour 0. " + HOW_TO_DRAW + "Draw a material "
    "people recognise, such as planks with seams and nails, or stones with gaps. Use speckle "
    "sparingly.",
    "props": "Redraw the prop. The drawing starts transparent. "
    + HOW_TO_DRAW
    + "First a silhouette "
    "people recognise (base, body, top), then a light top edge and a dark bottom edge, then "
    "small details.",
    "decor": "Furnish each room: props, and the free cell (x,y) each one stands on.",
    "idle": "For each room, one to three beats: the free cells (x,y) agents go to and their "
    "poses there. Then what agents do at the furniture for each kind of work.",
}


# --- what may be asked for --------------------------------------------------------------------

# Managers and leads pick from these. Asked in free words, they ordered light spilling onto
# the floor from a prop, and gradients from a palette, and no draft could ever do it.
POSES = [f"in the pose {p}" for p in get_args(art.Pose)]
CHANGES: dict[str, list[str]] = {
    "palette": [
        "make lighter",
        "make darker",
        "make warmer",
        "make cooler",
        "make more saturated",
        "make less saturated",
    ],
    "tiles": SHAPES,
    "props": [*SHAPES, "make its light bigger", "make its light smaller", "recolour its light"],
    "decor": [
        "add props",
        "remove props",
        "move props",
        "add particles",
        "remove particles",
        "recolour particles",
        "change the tint",
    ],
    "idle": [
        "add spots",
        "remove spots",
        "move spots",
        "change poses",
        "stay longer",
        "stay shorter",
    ],
}


def targets(slot: str, current: art.Art) -> list[str]:
    """What in this part a request can be about."""
    if slot == "palette":
        return sorted(current.palette.colors)
    if slot == "props":
        return sorted(current.props.props)
    return [*map(str, ROOMS), "wall"] if slot == "tiles" else [*map(str, ROOMS)]


def request(slot: str, current: art.Art, tool: str = "draw") -> Schema:
    """The fields of one thing asked of whoever uses `tool`; `team.in_words` puts them in words."""
    most = 4 if slot == "palette" else 1
    return form(
        {
            "where": listed({"enum": targets(slot, current)}, 1, most),
            "change": {"enum": CHANGES[slot] if tool == "draw" else BY_TOOL[tool]},
            # In free words the idle slot was asked for scrap piles and workbenches, which it can't
            # place: 40 of 58 refused drafts in two days, all for changing nothing.
            "detail": {"enum": POSES} if slot == "idle" else text(140),
        }
    )


# --- the form ---------------------------------------------------------------------------------


def _num(least: float, most: float) -> Schema:
    return {"type": "number", "minimum": least, "maximum": most}


def schema(slot: str, current: art.Art) -> Schema:
    """The JSON the worker must reply with. It starts with the idea, so that comes first."""
    colour: Schema = {"anyOf": [{"enum": sorted(current.palette.colors)}, HEX]}
    fields: Schema = {"idea": text(300)}
    if slot == "palette":
        fields["colors"] = form(dict.fromkeys(current.palette.colors, HEX))
    elif slot == "tiles":
        tile = {
            "tile": {"enum": [*ROOMS, "wall"]},
            "look": text(160),
            "colors": listed(colour, 4, 8),
            "draw": drawing(art.TILE_PX),
        }
        fields["tiles"] = listed(form(tile), 1, 1)
    elif slot == "props":
        light = form({"color": colour, "radius": _num(0.5, 7), "flicker": _num(0, 1)})
        prop = {
            # redraws only: nobody places a new prop, and beside nothing it always looks better
            "name": {"enum": sorted(current.props.props)},
            "look": text(160),
            "width": whole(6, 28),
            "height": whole(8, 28),
            "colors": listed(colour, 3, 8),
            "draw": drawing(28),
            "light": {"anyOf": [{"type": "null"}, light]},
        }
        fields["props"] = listed(form(prop), 1, 1)
    elif slot == "decor":
        names = {"enum": sorted(current.props.props)}
        fields["rooms"] = form(
            {
                r: listed(
                    form({"prop": names, "cell": {"enum": free_cells(slot, r, current)}}),
                    4,
                    PER_ROOM,
                )
                for r in ROOMS
            }
        )
        effect = {
            "room": {"enum": list(ROOMS)},
            "kind": {"enum": list(get_args(art.AmbientKind))},
            "rate": _num(0, 30),
            "color": colour,
            "speed": _num(-2, 2),
            "life_s": _num(0.3, 10),
        }
        fields["ambient"] = listed(form(effect), len(current.decor.ambient), art.MAX_AMBIENT)
        fields["darkness"] = _num(0.3, 0.95)
        fields["tint"] = form(dict.fromkeys(ROOMS, HEX))
    else:
        pose = {"enum": list(get_args(art.Pose))}
        fields["rooms"] = form(
            {
                r: listed(
                    form(
                        {
                            "spots": listed({"enum": free_cells(slot, r, current)}, 1, 8),
                            "poses": listed(pose, 1, 5),
                            "min_s": whole(1, 60),
                            "max_s": whole(1, 120),
                        }
                    ),
                    1,
                    3,
                )
                for r in ROOMS
            }
        )
        use = form({"pose": pose, "effect": {"enum": list(get_args(art.Effect))}})
        fields["interactions"] = form(dict.fromkeys(get_args(art.Activity), use))
    return form(fields)


# --- from the form to art data ----------------------------------------------------------------


def place(slot: str, where: str, s: Sprite, current: art.Art) -> dict[str, Any]:
    """A finished sprite as art data, for the one tile or prop it is meant for."""
    data = {"ramp": s.ramp, "rows": s.rows}
    if slot == "tiles":
        return {"wall": data} if where == "wall" else {"floors": {where: data}}
    light = current.props.props[where].light
    return {"props": {where: {"sprite": data, "light": light.model_dump() if light else None}}}


def _cell(text: str) -> list[int]:
    return [int(v) for v in text.split(",")]


def build(slot: str, form: dict[str, Any]) -> dict[str, Any]:
    """The filled-in form as art data (what the slot changes; `check_slot` merges the rest)."""
    if slot == "palette":
        return {"colors": form["colors"]}
    if slot == "tiles":
        n = art.TILE_PX
        drawn = {
            t["tile"]: {
                "ramp": t["colors"],
                "rows": paint(n, n, t["draw"], "0", len(t["colors"])),
            }
            for t in form["tiles"]
        }
        wall = {"wall": drawn.pop("wall")} if "wall" in drawn else {}
        return {"floors": drawn, **wall}
    if slot == "props":
        return {
            "props": {
                p["name"]: {
                    "sprite": {
                        "ramp": p["colors"],
                        "rows": paint(p["width"], p["height"], p["draw"], ".", len(p["colors"])),
                    },
                    "light": p["light"],
                }
                for p in form["props"]
            }
        }
    if slot == "decor":
        placed: dict[str, str] = {}
        for room in ROOMS:
            for p in form["rooms"][room]:
                placed.setdefault(p["cell"], p["prop"])  # a cell holds one prop: the first
        return {
            "placements": [
                {"prop": prop, "x": _cell(c)[0], "y": _cell(c)[1]} for c, prop in placed.items()
            ],
            **{k: form[k] for k in ("ambient", "darkness", "tint")},
        }
    beats = [
        {
            "room": room,
            "spots": [_cell(c) for c in dict.fromkeys(b["spots"])],
            "poses": list(dict.fromkeys(b["poses"])),
            "min_s": b["min_s"],
            "max_s": max(b["min_s"], b["max_s"]),
        }
        for room in ROOMS
        for b in form["rooms"][room]
    ]
    return {"beats": beats, "interactions": form["interactions"]}
