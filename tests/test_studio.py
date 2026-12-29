"""The art team: reading free art, the library, and orders from Colony and from outside."""

from __future__ import annotations

import json
import re
import struct
import zlib
from pathlib import Path
from typing import Any

import httpx
import pytest

from colony import art_gate, art_tools
from colony.art_direction import Assignment, strategy
from colony.floor import art
from colony.logs import EventLog
from colony.models import ChatMessage, Completion
from colony.policy import check_url
from colony.schemas import Role
from colony.studio import library as art_library
from colony.studio import orders, pixels, team
from colony.studio.desk import Desk, choices
from colony.studio.library import CATALOGUE, MAX_BYTES, Library
from colony.studio.pictures import png

STONE = [(20, 20, 24), (70, 70, 80), (120, 120, 130), (200, 200, 210)]


def stones(size: int = 32) -> bytes:
    """A busy, opaque picture in four greys."""
    return png(
        [[STONE[pixels.scatter(x // 3, y // 3, 1) % 4] for x in range(size)] for y in range(size)]
    )


def packed(kind: int, depth: int, w: int, h: int, raw: bytes, **more: bytes) -> bytes:
    def chunk(name: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
        )

    head = struct.pack(">IIBBBBB", w, h, depth, kind, 0, 0, 0)
    middle = b"".join(chunk(k.encode(), v) for k, v in more.items())
    body = chunk(b"IHDR", head) + middle + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + body


# --- reading pictures -------------------------------------------------------------------------


def test_a_picture_survives_being_written_and_read() -> None:
    px = pixels.read_png(stones())
    assert len(px) == 32 and all(p[:3] in STONE and p[3] == 255 for row in px for p in row)


def test_palette_pictures_with_two_bits_a_pixel() -> None:
    data = packed(3, 2, 4, 1, bytes([0, 0b00011011]), PLTE=bytes(range(12)), tRNS=b"\x00")
    assert pixels.read_png(data) == [
        [(0, 1, 2, 0), (3, 4, 5, 255), (6, 7, 8, 255), (9, 10, 11, 255)]
    ]


@pytest.mark.parametrize("kind", range(5))
def test_every_png_filter(kind: int) -> None:
    rows, before, raw = [[10, 20, 30, 250], [15, 5, 200, 9]], [0] * 4, b""
    for row in rows:
        line = []
        for i, v in enumerate(row):
            a, b, c = row[i - 1] if i else 0, before[i], before[i - 1] if i else 0
            p = a + b - c
            paeth = min((abs(p - a), 0, a), (abs(p - b), 1, b), (abs(p - c), 2, c))[2]
            line.append((v - (0, a, b, (a + b) // 2, paeth)[kind]) % 256)
        raw += bytes([kind, *line])
        before = row
    got = pixels.read_png(packed(0, 8, 4, 2, raw))
    assert [[p[0] for p in row] for row in got] == rows


@pytest.mark.parametrize(
    "data",
    [
        b"<html>not found</html>",
        b"\x89PNG\r\n\x1a\n",
        stones()[:90],
        packed(0, 8, 60000, 60000, b""),  # would unpack to gigabytes
        packed(0, 8, 4, 4, b"\0\0"),
        packed(3, 8, 1, 1, b"\0\x09", PLTE=b"\0\0\0"),
        packed(0, 8, 1, 1, b"\x09\0"),
    ],
)
def test_anything_but_a_small_whole_picture_is_refused(data: bytes) -> None:
    with pytest.raises(ValueError):
        pixels.read_png(data)


def test_fewer_colours_keep_a_small_bright_detail() -> None:
    greys = [[(v, v, v, 255) for v in range(40, 52)] for _ in range(8)]
    greys[3][3] = (255, 40, 0, 255)
    ramp, rows = pixels.fewer_colours(greys, 3)
    assert len(ramp) == 3 and (255, 40, 0, 255) in ramp and len(rows) == 8


# --- the library ------------------------------------------------------------------------------


def library(tmp_path: Path, answer: Any = None) -> tuple[Library, list[str]]:
    asked: list[str] = []

    def web(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return answer(request) if answer else httpx.Response(200, content=stones())

    log = EventLog(tmp_path / "events.jsonl")
    return Library(tmp_path / "library", log, httpx.MockTransport(web)), asked


def test_every_entry_is_from_a_known_pack_and_may_be_fetched() -> None:
    assert CATALOGUE["licence"] == "CC0-1.0" and len(CATALOGUE["commit"]) == 40
    for slot in art_library.KINDS:
        for name in art_library.names(slot):
            credit = art_library.credit(slot, name)
            assert credit["by"]
            check_url(Role.RESEARCHER, credit["url"])


def test_kept_files_have_short_names_of_their_own() -> None:
    paths = [p for kind in art_library.KINDS for p in CATALOGUE[kind].values()]
    kept = {art_library.kept_as(p) for p in paths}
    assert len(kept) == len({*paths}) and max(map(len, kept)) <= 20


def test_a_picture_is_fetched_once(tmp_path: Path) -> None:
    lib, asked = library(tmp_path)
    assert set(lib.pictures("object", ["anvil", "log"])) == {"anvil", "log"} and len(asked) == 2
    again = Library(lib.folder, lib.log, lib.transport)
    assert set(again.pictures("object", ["anvil"])) == {"anvil"} and len(asked) == 2


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(404),
        httpx.Response(302, headers={"location": "https://example.com/x.png"}),
        httpx.Response(200, content=b"<html></html>"),
        httpx.Response(200, content=b"x" * (MAX_BYTES + 1)),
    ],
)
def test_what_cannot_be_used_is_left_out_and_not_kept(
    tmp_path: Path, reply: httpx.Response
) -> None:
    lib, asked = library(tmp_path, lambda _: reply)
    assert lib.pictures("object", ["anvil"]) == {}
    assert len(asked) == 1 and not list(lib.folder.rglob("*.*"))


def test_materials_take_our_colours_from_dark_to_light() -> None:
    ours = {"mud": "#201810", "sand": "#c0a060", "clay": "#805030"}
    px = art_library.fit(pixels.read_png(stones()), 14, 14, fill=True)
    s = art_library.redrawn(px, ["sand", "mud", "clay", "mud"], ours)
    assert s.size == (14, 14) and s.ramp == ["mud", "clay", "sand"]


def test_an_object_moved_towards_our_colours_keeps_its_parts_apart() -> None:
    ours = {"iron": "#404050", "fire": "#ff7a3a"}
    brass, steel, dark = (pixels.towards(c, ours) for c in ("#d0a020", "#808090", "#202028"))
    assert len({brass, steel, dark}) == 3
    assert pixels.luminance(dark) < pixels.luminance(steel) < pixels.luminance(brass)
    assert pixels.towards("#808080", {}, 1.0) == "#808080"


# --- who does what ----------------------------------------------------------------------------


class Model:
    """Replies in turn, and remembers what it was asked."""

    def __init__(self, *replies: dict[str, Any]) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    def chat(self, model: str, messages: list[ChatMessage], **more: Any) -> Completion:
        self.prompts.append(messages[-1]["content"])
        assert choices(more["schema"], messages[-1]["content"]) == {}  # nothing left to guess
        return Completion(json.dumps(self.replies.pop(0)), model, 1, 1, 1)


DARK = ["floor_edge", "floor", "floor_alt", "wall"]
LOOK = {"names": ["cobblestones", "dark rock", "gravel", "rough bricks"]}
PICK = {"sees": "stones", "pick": 2, "idea": "a rough floor", "colours": DARK}
STRIPE = {"what": "stripe", "op": "rect", "x": 0, "y": 6, "w": 14, "h": 1, "color": 0}
ALL_OVER = {**STRIPE, "what": "cover", "y": 0, "h": 14}
GOOD = {
    "sees": "x",
    "meets_order": True,
    "clean": True,
    "one_of_the_set": True,
    "fixes": [{"change": "make it darker", "detail": "a bit"}],
    "report": "a solid piece",
}
OVEN = {"sees": "x", "likely": ["oven", "door", "bed"]}
CHEST = {"sees": "x", "likely": ["oven", "chest", "bed"]}
BAD = {**GOOD, "one_of_the_set": False}


def desk_for(tmp_path: Path, *replies: dict[str, Any], answer: Any = None) -> tuple[Any, ...]:
    model = Model(*replies)
    lib, _ = library(tmp_path, answer)
    return Desk(model, lib.log, "dark and warm"), lib, model  # type: ignore[arg-type]


FLOOR = Assignment(slot="tiles", objective="workshop: stone", where="workshop")


def test_colony_orders_a_tile_and_gets_art_data_back(tmp_path: Path) -> None:
    now = art.default_art()
    briefed = {"brief": "cold rough stone", "tool": "find"}
    desk, lib, model = desk_for(tmp_path, briefed, LOOK, PICK)
    tool, order = art_tools.direct(desk, FLOOR, "stone", now)
    made = art_tools.make(desk, FLOOR, "stone", now, lib, tool, order)
    assert made and made.piece and made.piece.source and made.tool == "find"
    assert made.piece.source["name"] == "dark rock" and "2 dark rock" in model.prompts[2]
    for said in [*team.TOOLS.values(), "cobblestones"]:  # it knows what each tool can do
        assert said in model.prompts[0]
    assert all("cold rough stone" in p for p in model.prompts[1:])
    new, why = art_gate.check("tiles", made.data, now)
    assert why == "" and new is not None and new.tiles.wall == now.tiles.wall


def test_only_single_pieces_are_ordered(tmp_path: Path) -> None:
    desk, _, model = desk_for(tmp_path)
    task = Assignment(slot="decor", objective="workshop: add props", where="workshop")
    assert art_tools.direct(desk, task, "x", art.default_art()) == ("draw", None)
    assert model.prompts == []


def test_a_found_prop_fits_its_place_and_keeps_its_light(tmp_path: Path) -> None:
    now = art.default_art()
    lit = next(n for n, p in now.props.props.items() if p.light and len(p.sprite.rows[0]) <= 14)
    task = Assignment(slot="props", objective="a new look", where=lit)
    look = {"names": ["anvil", "log", "steel locker", "boiler generator"]}
    pick = {"sees": "x", "pick": 1, "idea": "x", "colours": "closer to ours", "light": "darker"}
    desk, lib, _ = desk_for(tmp_path, look, pick)
    made = art_tools.make(desk, task, "x", now, lib, "find", art_tools.order(task, "x", now))
    assert made is not None
    prop = made.data["props"][lit]
    assert prop["light"] == now.props.props[lit].light.model_dump()  # type: ignore[union-attr]
    assert len(prop["sprite"]["rows"][0]) <= art.TILE_PX + 2


def test_both_draws_on_what_was_found_and_keeps_it_next_time(tmp_path: Path) -> None:
    order = art_tools.order(FLOOR, "stone", art.default_art())
    assert order is not None
    drawn = {"idea": "a warm stripe", "colors": ["light_warm"], "draw": [ALL_OVER, STRIPE]}
    desk, lib, model = desk_for(tmp_path, LOOK, PICK, drawn, drawn)
    made = team.make(desk, order, "both", lib)
    assert made is not None and made.tool == "both"
    rows, ramp = made.sprite.rows, made.sprite.ramp
    assert ramp[-1] == "light_warm" and set(rows[6]) == {str(len(ramp) - 1)}
    assert made.base is not None  # the box over everything was left out: the stones still show
    before = pixels.make_room(made.base, team.KEPT, order.palette).rows
    same = sum(a == b for x, y in zip(rows, before, strict=True) for a, b in zip(x, y, strict=True))
    assert same >= 0.7 * 14 * 14
    again = team.make(desk, order, "both", lib, "add a second stripe", made)
    assert again is not None and again.source == made.source and len(model.prompts) == 4


@pytest.mark.parametrize("nothing", ["no pick", "no web"])
def test_what_the_library_lacks_is_drawn(tmp_path: Path, nothing: str) -> None:
    drawn = {"idea": "planks", "colors": DARK, "draw": [STRIPE] * 6}
    if nothing == "no pick":
        desk, lib, _ = desk_for(tmp_path, LOOK, {**PICK, "pick": 0}, drawn)
    else:
        desk, lib, _ = desk_for(tmp_path, LOOK, drawn, answer=lambda _: httpx.Response(503))
    order = art_tools.order(FLOOR, "stone", art.default_art())
    assert order is not None
    made = team.make(desk, order, "find", lib)
    assert made is not None and made.tool == "draw" and made.source is None


def test_the_manager_says_what_matters_not_how(tmp_path: Path) -> None:
    job = {
        "slot": "tiles",
        "where": ["workshop"],
        "change": "give it a new look",
        "detail": "rough stone",
        "done_when": "stones show",
    }
    desk, _, model = desk_for(tmp_path, {"theme": "stone and iron", "assignments": [job]})
    [task] = strategy(desk, ["tiles", "palette"], art.default_art(), {}).assignments
    assert (task.slot, task.where) == ("tiles", "workshop") and "rough stone" in task.objective
    assert "cobblestones" not in model.prompts[0]


# --- the studio works for anyone --------------------------------------------------------------


def test_an_outside_order_is_delivered_with_its_source(tmp_path: Path) -> None:
    look = {"names": ["wooden chest", "anvil", "log", "tombstone"]}
    pick = {"sees": "x", "pick": 1, "idea": "a chest", "colours": "its own", "light": "as it is"}
    replies = [
        {"brief": "oak", "tool": "find"},
        *[look, pick, OVEN, OVEN],  # nobody sees a chest in the first one
        *[look, pick, CHEST, BAD],
        *[look, pick, OVEN, CHEST, GOOD],
    ]
    desk, lib, model = desk_for(tmp_path, *replies)
    order = orders.parse("a treasure chest for a pirate game", "chest", "object", "32x32", "")
    ok, said = orders.deliver(desk, order, lib, tmp_path / "out")
    assert ok and "a solid piece" in said and not model.replies
    assert "looks like a oven or a door or a bed, not a chest" in model.prompts[5]
    assert "make it darker" in model.prompts[9]  # sent back twice, with what to change
    assert not any("our colours" in p for p in model.prompts)  # this client set none
    px = pixels.read_png((tmp_path / "out" / "chest-1.png").read_bytes())
    assert len(px) == len(px[0]) == 32
    about = json.loads((tmp_path / "out" / "chest-1.json").read_text(encoding="utf-8"))
    assert about["found"]["by"] == "Kenney" and about["found"]["licence"] == "CC0-1.0"
    assert not any("colony" in p.lower() or "dashboard" in p.lower() for p in model.prompts)


@pytest.mark.parametrize(
    "bad", [{"size": "9000x9000"}, {"size": "big"}, {"palette": "wood=brown"}, {"what": " "}]
)
def test_an_order_that_makes_no_sense_is_refused(bad: dict[str, str]) -> None:
    fields = {"what": "a chest", "name": "chest", "kind": "object", "size": "16x16", "palette": ""}
    with pytest.raises(ValueError):
        orders.parse(**{**fields, **bad})


def test_the_studio_knows_nothing_of_its_clients() -> None:
    general = {"coding", "logs", "models", "policy", "schemas", "studio"}
    for path in Path(team.__file__).parent.glob("*.py"):
        used = re.findall(r"^(?:from|import) colony\.?(\w*)", path.read_text("utf-8"), re.M)
        assert set(used) <= general, path.name


def test_adopted_art_that_stops_fitting_is_reported(tmp_path: Path) -> None:
    """A new desk once stood on an adopted idle spot, and the whole slot vanished in silence."""
    data = art.default_art().idle.model_dump(mode="json")
    data["beats"][0]["spots"] = [[0, 0]]  # inside a wall
    (tmp_path / "idle.json").write_text(json.dumps(data), encoding="utf-8")
    log = EventLog(tmp_path / "e.jsonl")
    assert art.load(tmp_path, log).idle == art.default_art().idle
    assert '"art.unfit"' in log.path.read_text(encoding="utf-8")


# --- repainting -------------------------------------------------------------------------------


def test_repainting_changes_one_colour_and_keeps_its_shades() -> None:
    bottle = pixels.Sprite(["#1c1a20", "#208040", "#60d080", "#a0a4a8"], ["0123", "0112"])
    red = pixels.repainted(bottle, "green", "red")
    assert [pixels.called(pixels.rgb(c)) for c in red.ramp] == ["black", "red", "red", "grey"]
    assert (red.ramp[0], red.ramp[3], red.rows) == (bottle.ramp[0], bottle.ramp[3], bottle.rows)
    assert pixels.luminance(red.ramp[1]) < pixels.luminance(red.ramp[2])


def test_repainting_a_colour_that_isnt_there_takes_the_main_one() -> None:
    chest = pixels.Sprite(["#1c1a20", "#8a5a30", "#a0a4a8"], ["0000", "1112"])
    assert pixels.repainted(chest, "green", "purple").ramp[0] == "#1c1a20"
    assert pixels.called(pixels.rgb(pixels.repainted(chest, "green", "purple").ramp[1])) == "purple"


@pytest.mark.parametrize("paint", pixels.PAINTS)
def test_every_paint_looks_like_its_name(paint: str) -> None:
    grey = pixels.Sprite(["#404448", "#808488", "#b0b4b8"], ["012"])
    names = [pixels.called(pixels.rgb(c)) for c in pixels.repainted(grey, "grey", paint).ramp]
    assert names.count(paint) >= 2


def test_a_refused_sprite_is_not_offered_again(tmp_path: Path) -> None:
    look = {"names": ["wooden barrel", "anvil", "log", "tombstone"]}
    again = {"names": ["anvil", "log", "tombstone", "key"]}
    pick = {"sees": "x", "pick": 1, "idea": "x", "repaint": "nothing", "repaint_to": "red"}
    replies = [{"brief": "oak", "tool": "find"}, look, pick, OVEN, OVEN]
    desk, lib, model = desk_for(tmp_path, *replies, again, pick, {**OVEN, "likely": ["keg"]}, GOOD)
    order = orders.parse("a keg", "keg", "object", "32x32", "")
    assert orders.deliver(desk, order, lib, tmp_path / "out")[0]
    offered = [
        model.prompts[k].partition("made by people")[2].partition("Choose")[0] for k in (1, 5)
    ]
    assert ["wooden barrel" in names for names in offered] == [True, False]
    assert json.loads((tmp_path / "out" / "keg-1.json").read_text())["found"]["name"] == "anvil"


def test_all_of_it_can_be_repainted_but_the_outline() -> None:
    fish = pixels.Sprite(["#1c1a20", "#ff4010", "#f8b0c0", "#a0a4a8"], ["0123"])
    blue = pixels.repainted(fish, pixels.ALL, "blue")
    names = [pixels.called(pixels.rgb(c)) for c in blue.ramp]
    assert names == ["black", "blue", "blue", "blue"]


def test_a_delivery_has_the_size_that_was_ordered() -> None:
    ink = (9, 9, 9, 255)
    px = pixels.filling([[ink, ink, ink]], 8, 8)
    assert (len(px), len(px[0])) == (8, 8)
    assert [sum(p == ink for p in row) for row in px] == [0, 0, 0, 6, 6, 0, 0, 0]
    assert len(pixels.filling([[ink] * 8] * 8, 8, 8)) == 8


def test_what_the_library_has_no_shape_for_is_drawn_when_asked(tmp_path: Path) -> None:
    pick = {"sees": "x", "pick": 1, "idea": "x", "repaint": "nothing", "repaint_to": "red"}
    look = {"names": ["gold medallion", "gold coin", "anvil", "log"]}
    redo = {**BAD, "fixes": [{"change": team.DRAW_ONE, "detail": "a crown has points"}]}
    steps = [{**STRIPE, "y": 3 * k, "h": 3, "w": 20, "color": k % 3} for k in range(8)]
    drawn = {"idea": "a crown", "colors": ["#ffd040", "#c08010", "#fff0a0"], "draw": steps}
    seen = {**OVEN, "likely": ["crown"]}
    replies = [{"brief": "gold", "tool": "find"}, look, pick, seen, redo, drawn, seen, GOOD]
    desk, lib, model = desk_for(tmp_path, *replies)
    order = orders.parse("a crown", "crown", "object", "24x24", "")
    ok, said = orders.deliver(desk, order, lib, tmp_path / "out")
    assert ok, said
    assert not model.replies
    assert "a crown has points" in model.prompts[5]


def test_a_piece_without_the_colour_that_was_ordered_goes_back() -> None:
    order = team.Order("a blue shield", "shield", colour="blue")
    grey = pixels.Sprite(["#3f2631", "#c0cbdc", "#8b9bb4"], ["0000", "0120", "0210"])
    assert (
        "it isn't blue: repaint a colour" in team.sound(order, team.Piece("find", grey, "", {}))[1]
    )
    blue = pixels.repainted(grey, pixels.ALL, "blue")
    assert team.sound(order, team.Piece("find", blue, "", {})) == (blue, "")


def test_gold_counts_as_yellow_and_the_outline_as_nothing() -> None:
    gold = pixels.Sprite(["#3f2631", "#c08020", "#ffd040"], ["0000", "0120"])
    assert pixels.share(gold, {}, "yellow") == 1 and pixels.share(gold, {}, "blue") == 0
