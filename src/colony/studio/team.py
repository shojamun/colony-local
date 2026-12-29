"""The art team, and how an order goes through it:

    direct   the art director reads the order and picks the tool: find, draw or both
    find     the researcher picks a sprite from the library of free art, and code fits it to
             the size and colours wanted
    draw     the artist draws with simple shapes, on nothing or on what was found
    judge    the art director looks at the result: is it what was asked, and one of the set?

`commission` runs a whole order. A client with rules of its own calls the steps itself.
"""

from __future__ import annotations

import random
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from colony.logs import EventLog
from colony.studio import pictures, pixels
from colony.studio.desk import (
    HEX,
    Desk,
    Outcome,
    Review,
    Schema,
    compact,
    form,
    listed,
    produce,
    text,
    whole,
)
from colony.studio.library import Library, as_found, credit, fit, names, redrawn
from colony.studio.pixels import MOST_COLOURS, Sprite

LOOK_AT = 12  # most pictures on one sheet
STEPS = 24  # most drawing steps in one sprite
COVERED = 0.3  # how much of a found sprite boxes may hide
ENOUGH = 0.2  # of a piece has to have the colour that was ordered
KEPT = 5  # colours a found sprite keeps when more is drawn on it
DRAFT_TOKENS = 4000

# What each tool can do, as whoever chooses between them hears it.
TOOLS = {
    "find": "takes a sprite from a library of free pixel art made by people, fits its size and "
    "can repaint one of its colours, such as the green part red. Best for real materials and "
    "recognisable objects. It can't change shapes or make something the library doesn't have",
    "draw": "draws with boxes, outlines and speckles. Best for something simple, or for exactly "
    "what you describe. It can't do fine detail, curves or shading",
    "both": "finds a sprite, then draws a few shapes on top of it. Best for a found object that "
    "needs something of ours, such as a glowing screen or a coloured stripe. A plain material is "
    "better found alone",
}

SHAPES = [
    "add shapes",
    "remove shapes",
    "make shapes bigger",
    "make shapes smaller",
    "move shapes",
    "make it lighter",
    "make it darker",
    "raise the contrast",
    "lower the contrast",
    "change a colour",
]
# A found sprite keeps its shapes: another one can be picked, or its colours changed.
TO_OURS = "bring it closer to our colours"  # there have to be some
REPAINT = "repaint a colour"
DRAW_ONE = "draw a new one"  # when the library has nothing of the right shape
FOUND = ["pick another one", DRAW_ONE, REPAINT, "make it lighter", "make it darker", TO_OURS]
CHANGES = {"find": FOUND, "draw": SHAPES, "both": [*FOUND, *SHAPES[:5]]}


@dataclass(frozen=True)
class Order:
    """What a client wants. The look it should have is in `Desk.about`."""

    task: str  # what it is and what matters about it
    name: str  # what it must be recognised as
    kind: str = "object"  # or "tile", which repeats in every direction
    width: int = 28  # the room there is: an object may be smaller
    height: int = 28
    palette: dict[str, str] = field(default_factory=dict)  # the client's colours, by name
    brief: str = ""  # the art director's, once there is one
    colour: str = ""  # one of pixels.PAINTS, if the client named the colour it should mostly have

    def text(self) -> str:
        return self.task + (f"\nThe art director says: {self.brief}" if self.brief else "")

    def colours(self) -> str:
        have = ", ".join(f"{k} {v}" for k, v in self.palette.items())
        return f"Our colours: {have}." if have else ""


@dataclass(frozen=True)
class Piece:
    """One attempt, whichever tool made it."""

    tool: str  # what was used, which is "draw" when the library had nothing
    sprite: Sprite
    idea: str
    form: dict[str, Any]  # as filled in, to show back when changes are asked for
    base: Sprite | None = None  # what was found, before anything was drawn on it
    source: dict[str, str] | None = None


# --- the art director -------------------------------------------------------------------------

_DIRECT = """
You are the art director. Work comes from several hands, and you make it look like one set.
The order: {task}
It is one {kind} of at most {w}x{h} pixels, and people must recognise it as: {name}.
{colours}{around}
Pick the tool for it:
{tools}
The library's {kind}s: {names}.
Then brief whoever makes it: what it is made of, its main colours, and the one thing people
should notice first. Ask only for what the tool can do. Name likely picks from the library if you
use it: the shape counts, not the name, as a cabinet can serve as a server."""


def direct(
    desk: Desk,
    order: Order,
    picture: bytes | None = None,
    shown: str = "",
    log: EventLog | None = None,
) -> tuple[str, Order]:
    """(the tool, the order with the brief). `picture` is what it will stand among."""
    schema = form({"brief": text(300), "tool": {"enum": list(TOOLS)}})
    prompt = _DIRECT.format(
        task=order.task,
        kind=order.kind,
        w=order.width,
        h=order.height,
        name=order.name,
        colours=order.colours()
        or "No colours were set: found art keeps its own, so don't ask it for others.",
        around=f"\nThe picture shows {shown}." if picture else "",
        tools="\n".join(f"- {k}: {v}." for k, v in TOOLS.items()),
        names=", ".join(names(order.kind)),
    )
    said = desk.ask("art_director", prompt, schema, 400, picture, log)
    if said is None or said.get("tool") not in TOOLS:
        return "both", order
    (log or desk.log).emit(
        "art.directed",
        agent="art_director",
        piece=order.name,
        tool=said["tool"],
        text=said["brief"],
    )
    return str(said["tool"]), replace(order, brief=str(said["brief"]))


_NAME_IT = """
The picture shows one small piece of pixel art, enlarged. Say what you see: its shape, parts and
colours. Then name the three things it most likely shows, likeliest first, from this list:
{things}."""

# What a piece could be taken for, besides what it should be and the rest of its set.
THINGS = (
    *("anvil", "barrel", "bed", "bookshelf", "crate", "door", "fountain", "lamp", "mushroom"),
    *("oven", "plant", "robot", "server", "skull", "statue", "suitcase", "sword", "table"),
    *("television", "tombstone", "treasure chest", "window"),
)


def mistaken(
    desk: Desk, order: Order, sprite: pictures.Drawn, others: Sequence[str] = ()
) -> list[str]:
    """What it looks like to someone who isn't told what it should be; empty when they see it.

    Told "this is a workbench", every reviewer saw one in what looked like an oven, and scored it
    above the real one. Asked blind, with the list in two orders, the model knew 12 of our 14
    props and 1 of 7 impostors.
    """
    words = set(order.name.lower().split())
    things = {t for t in (*THINGS, *others) if not words & set(t.lower().split())}
    big = max(2, 280 // max(len(sprite.rows), len(sprite.rows[0])))
    picture = pictures.png(pictures.side_by_side([pictures.one(order.palette, sprite, big)]))
    seen: list[str] = []
    for k in range(2):
        options = sorted({order.name, *things})
        random.Random(k).shuffle(options)
        schema = form({"sees": text(200), "likely": listed({"enum": options}, 3, 3)})
        prompt = _NAME_IT.format(things=", ".join(options))
        said = desk.ask("tester", prompt, schema, 300, picture)
        if said is None or order.name in said["likely"]:
            return []
        seen += said["likely"]
    return list(dict.fromkeys(seen))[:3]


def not_it(name: str, seen: list[str]) -> Review:
    """Sends a piece back that people would take for something else."""
    looks = f"Shown without its name, it looks like a {' or a '.join(seen)}, not a {name}"
    fix = f"{looks}. Pick another one, or draw a clearer outline of it."
    return Review(send_up=False, feedback=fix, report=looks)


_JUDGE = """
You are the art director. This was made for: {task}
The idea: {idea}
{shown}
{asked}
Say what you really see. Then judge it as it looks, not as it is described:
- meets_order: does it do what was asked? "Done when", if there is one, decides. {limits}
- clean: is it deliberate? Random specks, shapes nobody would recognise, or clutter are not.
- one_of_the_set: would people know at once that it is {name}, and does it look as if the same
  artist made the rest: similar colours, light and level of detail?
Good enough is enough. In "fixes", give the one or two changes that would matter most. The report
is one line for whoever ordered it: what was made and how good it is."""


def judge(
    desk: Desk,
    task: str,
    name: str,
    idea: str,
    shown: str,
    picture: bytes | None,
    fix: Schema,
    asked: str = "",
    limits: str = "",
    log: EventLog | None = None,
) -> Review:
    """`fix` is what may be asked for: `asked` puts a filled-in one in words."""
    yes = {"type": "boolean"}
    checks = ("meets_order", "clean", "one_of_the_set")
    fields = {"sees": text(300), **dict.fromkeys(checks, yes), "fixes": listed(fix, 1, 2)}
    if asked:
        asked = f"You sent the last draft back with: {asked}\nIf that is done, ask no more of it."
    prompt = _JUDGE.format(
        task=task,
        idea=idea,
        shown=f"The picture shows {shown}." if picture else shown,
        asked=asked,
        limits=limits,
        name=name,
    )
    said = desk.ask(
        "art_director", prompt, form({**fields, "report": text(160)}), 700, picture, log
    )
    if said is None:
        return Review(send_up=True, report="the art director's review was cut off")
    fixes = "; ".join(in_words(f) for f in said.get("fixes", []))
    good = all(said.get(k) is True for k in checks)
    return Review(send_up=good, feedback=fixes, report=str(said.get("report", "")))


def in_words(fix: dict[str, Any]) -> str:
    where = ", ".join(dict.fromkeys(fix.get("where", [])))
    return f"{where + ': ' if where else ''}{fix['change']}. {fix['detail']}".strip()


# --- the researcher ---------------------------------------------------------------------------

_LOOK = """
You are the researcher. Your order: {task}
You have a library of free pixel art made by people: {names}.
Choose the names worth looking at for the order, from the likeliest to the more surprising.
What has the right shape matters, not what it is called.{again}"""

_PICK = """
You are the researcher. Your order: {task}{again}
The picture shows what the library has, numbered: {listed}.
Say what you see, then pick the number that does the job best. {judge_by} Pick 0 only if none
could serve as {name}. {colours}"""


def find(
    desk: Desk,
    order: Order,
    library: Library,
    feedback: str = "",
    last: Piece | None = None,
    log: EventLog | None = None,
    refused: Collection[str] = (),
) -> Piece | None:
    """A sprite from the library, or None when nothing there fits. The `refused` aren't shown:
    told to pick another, the researcher picked the same unreadable barrel three times."""
    had = last.source["name"] if last and last.source else ""
    left = [n for n in names(order.kind) if n not in refused]
    again = f"\nLast time you picked {had}. {feedback}" if had else f"\n{feedback}" * bool(feedback)
    schema = form({"names": listed({"enum": left}, 4, LOOK_AT)})
    prompt = _LOOK.format(task=order.text(), again=again, names=", ".join(left))
    said = desk.ask("researcher", prompt, schema, 400, log=log) or {}
    wanted = list(dict.fromkeys([*([had] if had in left else []), *said.get("names", [])]))[
        :LOOK_AT
    ]
    tile = order.kind == "tile"
    found = {
        name: fit(px, order.width, order.height, fill=tile)
        for name, px in library.pictures(order.kind, wanted).items()
    }
    if not found:
        return None
    fields: Schema = {"sees": text(300), "pick": whole(0, len(found)), "idea": text(300)}
    ours = ""
    if tile and order.palette:
        fields["colours"] = listed({"enum": sorted(order.palette)}, 3, 6)
        ours = "Then our colours to redraw it in: they replace its own, from dark to light. "
    else:
        fields["repaint"] = {"enum": ["nothing", pixels.ALL, *pixels.PAINTS]}
        fields["repaint_to"] = {"enum": list(pixels.PAINTS)}
        fields["colours"] = {"enum": ["its own", *["closer to ours"][: len(order.palette)]]}
        fields["light"] = {"enum": ["darker", "as it is", "lighter"]}
        ours = (
            "Then its colours. If the order wants another colour than it has, repaint that part: "
            "a green shirt becomes red with repaint green, repaint_to red. Repaint all of "
            "it only if no other colour may be left. If its colours are right, repaint nothing. "
            "Last, how to fit it in with the rest: its colours, and its light. "
        )
    shown = [as_found(px) for px in found.values()]
    prompt = _PICK.format(
        task=order.text(),
        again=again,
        name=order.name,
        judge_by=(
            "Go by the pattern: the colours will be replaced."
            if tile and order.palette
            else "Go by the shape: any colour can be repainted."
        ),
        listed=", ".join(f"{i} {n}" for i, n in enumerate(found, 1)),
        colours=ours + order.colours(),
    )
    choice = desk.ask("researcher", prompt, form(fields), 700, pictures.sheet({}, shown, tile), log)
    if choice is None or not 1 <= choice.get("pick", 0) <= len(found):
        return None
    name = list(found)[choice["pick"] - 1]
    if tile and order.palette:
        sprite = redrawn(found[name], choice["colours"], order.palette)
    else:
        sprite = as_found(found[name])
        if choice.get("repaint", "nothing") != "nothing":
            sprite = pixels.repainted(sprite, choice["repaint"], choice["repaint_to"])
        light = {"darker": 0.65, "lighter": 1.35}.get(choice.get("light", ""), 1.0)
        palette = order.palette if choice.get("colours") == "closer to ours" else {}
        sprite = replace(sprite, ramp=[pixels.towards(c, palette, light) for c in sprite.ramp])
    source = credit(order.kind, name)
    (log or desk.log).emit(
        "art.found", agent="researcher", piece=order.name, looked_at=list(found), **source
    )
    return Piece("find", sprite, f"{name}: {choice['idea']}", choice, sprite, source)


# --- the artist -------------------------------------------------------------------------------


def drawing(size: int, least: int = 6, most: int = STEPS) -> Schema:
    """Each step says what it draws before its numbers. Without that, half of the tile drafts
    fell into a loop: one box in the same place, in turning colours, until the steps ran out."""
    step = {
        "what": {"type": "string", "minLength": 3, "maxLength": 30},
        "op": {"enum": ["rect", "outline", "speckle"]},
        "x": whole(0, size - 1),
        "y": whole(0, size - 1),
        "w": whole(1, size),
        "h": whole(1, size),
        "color": whole(0, MOST_COLOURS - 1),
    }
    return listed(form(step), least, most)


HOW_TO_DRAW = (
    "Steps paint over each other in order. rect is a filled box, outline a "
    "box's 1-pixel border, speckle a few scattered pixels. x,y is the top left pixel, y grows "
    "downward, and color is an index into your colours. Say what each step draws, such as top "
    "left plate or rivet, and draw each thing once. "
)

_DRAW = """
You are a pixel artist. Your order: {task}
People must recognise it as: {name}.

{start}
{how}{colours}
{again}
Say your idea in a sentence or two, then fill in the form. Reply with JSON only."""


def _sparing(steps: list[dict[str, Any]], w: int, h: int) -> list[dict[str, Any]]:
    """Without the boxes that would hide what was found: asked for it, the artist still laid
    flat slabs over half of a stone floor."""
    kept, covered = [], set[tuple[int, int]]()
    for s in steps:
        if s["op"] == "rect":
            across = range(s["x"], min(w, s["x"] + s["w"]))
            box = {(x, y) for x in across for y in range(s["y"], min(h, s["y"] + s["h"]))}
            if len(covered | box) > COVERED * w * h:
                continue
            covered |= box
        kept.append(s)
    return kept


_EMPTY = {
    "tile": "It is a tile of {w}x{h} pixels that repeats, so its edges must meet. It starts "
    "filled with colour 0. Draw a material people recognise, with detail running both ways.",
    "object": "It is {w} pixels wide and {h} high, starts see-through and stands on its bottom "
    "edge. First a silhouette people recognise, then a light top edge and a dark bottom edge, "
    "then small details.",
}
_ON_TOP = (
    "The picture shows {found}, found in a library of free pixel art, enlarged. It is {w} pixels "
    "wide and {h} high. Draw on top of it, only where the order needs something it doesn't have: "
    "most of what was found should stay visible. Your colours are added to its own."
)


def draw(
    desk: Desk,
    order: Order,
    found: Piece | None = None,
    feedback: str = "",
    last: Piece | None = None,
    log: EventLog | None = None,
) -> Piece | None:
    """A drawing on nothing, or on top of what was `found`; None when the reply was cut off."""
    base = pixels.make_room(found.base, KEPT, order.palette) if found and found.base else None
    w, h = base.size if base else (order.width, order.height)
    start = _ON_TOP if base else _EMPTY[order.kind]
    prompt = _DRAW.format(
        task=order.text(),
        name=order.name,
        start=start.format(w=w, h=h, found=found.source["name"] if found and found.source else ""),
        how=HOW_TO_DRAW,
        colours=order.colours(),
        again=(f"Your last draft: {compact(last.form)}\n" if last else "") + feedback,
    )
    colour: Schema = {"anyOf": [{"enum": sorted(order.palette)}, HEX]} if order.palette else HEX
    colours = listed(colour, 1, MOST_COLOURS - KEPT) if base else listed(colour, 3, MOST_COLOURS)
    steps = drawing(max(w, h), 1, 10) if base else drawing(max(w, h))
    schema = form({"idea": text(300), "colors": colours, "draw": steps})
    picture = None
    if base:
        picture = pictures.png(pictures.side_by_side([pictures.one(order.palette, base)]))
    said = desk.ask("executor", prompt, schema, DRAFT_TOKENS, picture, log)
    if said is None:
        return None
    ground: str | list[str] = "0" if order.kind == "tile" else "."
    todo, ramp = said["draw"], [*(base.ramp if base else []), *said["colors"]]
    if base:
        ground, todo = base.rows, _sparing(todo, w, h)
    rows = pixels.paint(w, h, todo, ground, len(said["colors"]), len(base.ramp) if base else 0)
    sprite, idea = Sprite(ramp, rows), str(said.get("idea", ""))
    if base and found and found.source:
        idea = f"{found.source['name']}, with more drawn on it: {idea}"
        return Piece("both", sprite, idea, said, found.base, found.source)
    return Piece("draw", sprite, idea, said)


# --- a whole order ----------------------------------------------------------------------------


def make(
    desk: Desk,
    order: Order,
    tool: str,
    library: Library,
    feedback: str = "",
    last: Piece | None = None,
    log: EventLog | None = None,
    refused: Collection[str] = (),
) -> Piece | None:
    """A draft with that tool. What the library doesn't have is drawn, and worked on from then."""
    if DRAW_ONE in feedback or len(refused) > 1 or (last and last.tool == "draw"):
        tool = "draw"
    fetch = any(c in feedback.lower() for c in ("pick another", REPAINT))
    if tool == "both" and last and last.tool == "both" and not fetch:
        return draw(desk, order, last, feedback, last, log)  # keep what was found
    if tool in ("find", "both"):
        found = find(desk, order, library, feedback, last, log, refused)
        if found and tool == "find":
            return found
        if found:
            return draw(desk, order, found, feedback, None, log)
        (log or desk.log).emit("art.nothing_found", agent="researcher", piece=order.name)
    return draw(desk, order, None, feedback, last if last and last.tool == "draw" else None, log)


def sound(order: Order, piece: Piece) -> tuple[Sprite | None, str]:
    """The least a client may expect: (the sprite, "") or why not."""
    rows = piece.sprite.rows
    solid = "".join(rows).replace(".", "")
    if len(set(solid)) < 3:
        return None, f"it has {len(set(solid))} colours; use at least 3"
    if order.colour and pixels.share(piece.sprite, order.palette, order.colour) < ENOUGH:
        return None, f"it isn't {order.colour}: {REPAINT}, the main part or all of it"
    if order.kind == "tile":
        lines = len(set(rows)) + len(set(zip(*rows, strict=True)))
        need = (order.width + order.height) // 3
        return (piece.sprite, "") if lines >= need else (None, "it is too flat: add detail")
    if len(solid) < 0.2 * len(rows) * len(rows[0]):
        return None, "most of it is empty: make the drawing fill its space"
    return piece.sprite, ""


def commission(
    desk: Desk, order: Order, library: Library, tool: str | None = None
) -> Outcome[Piece, Sprite]:
    """An order from start to finish, for any project."""
    picked, order = direct(desk, order)
    use = tool or picked
    refused: set[str] = set()  # sprites nobody saw the right thing in

    def drafted(feedback: str, last: Piece | None) -> Piece | None:
        return make(desk, order, use, library, feedback, last, refused=refused)

    def judged(piece: Piece, sprite: Sprite, asked: str) -> Review:
        if order.kind == "object" and (seen := mistaken(desk, order, sprite)):
            refused.update([piece.source["name"]] if piece.source else [])
            return not_it(order.name, seen)
        times = 3 if order.kind == "tile" else 1
        big = max(2, 280 // (max(sprite.size) * times))
        picture = pictures.png(
            pictures.side_by_side([pictures.one(order.palette, sprite, big, times)])
        )
        can = [c for c in CHANGES[piece.tool] if order.palette or c != TO_OURS]
        fix = form({"change": {"enum": can}, "detail": text(140)})
        w, h = sprite.size
        small = f"It is only {w}x{h} pixels: small parts can only be a few plain pixels."
        shown = f"it enlarged{', repeated as it will be' if times > 1 else ''}"
        return judge(desk, order.text(), order.name, piece.idea, shown, picture, fix, asked, small)

    def noted(what: str, k: int, why: str, piece: Piece | None) -> None:
        used = piece.tool if piece else use
        desk.log.emit(
            f"order.{what}", agent="art_director",
            piece=order.name, attempt=k, tool=used, reason=why[:300],
        )  # fmt: skip

    return produce(drafted, lambda p: sound(order, p), judged, noted)
