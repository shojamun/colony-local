"""The forms workers fill in: whatever a form allows must be usable, and the rules are told."""

from __future__ import annotations

import random
import struct
import zlib
from typing import Any

import pytest

from colony import art_forms, art_gate, art_picture
from colony.floor import art
from colony.floor.layout import ROOMS, keep_clear
from colony.quality import texture
from colony.studio.pixels import paint

SLOTS = ["palette", "tiles", "props", "decor", "idle"]


def fill(s: dict[str, Any], rng: random.Random) -> Any:
    """Any reply the schema allows, as Ollama could produce it."""
    if "enum" in s:
        return rng.choice(s["enum"])
    if "anyOf" in s:
        return fill(rng.choice(s["anyOf"]), rng)
    kind = s["type"]
    if kind == "object":
        return {k: fill(v, rng) for k, v in s["properties"].items()}
    if kind == "array":
        return [fill(s["items"], rng) for _ in range(rng.randint(s["minItems"], s["maxItems"]))]
    if kind == "integer":
        return rng.randint(s["minimum"], s["maximum"])
    if kind == "number":
        return rng.uniform(s["minimum"], s["maximum"])
    if kind == "null":
        return None
    if s.get("pattern", "").startswith("^#"):
        return f"#{rng.randrange(1 << 24):06x}"
    return "lamp_" + rng.choice("abcdef") * 3


@pytest.mark.parametrize("slot", SLOTS)
def test_whatever_the_form_allows_has_the_shape_of_art(slot: str) -> None:
    """A form can still be bad art, but never unusable data: unknown colours, missing fields,
    taken cells and ragged rows were most of what got rejected."""
    now = art.default_art()
    rng = random.Random(7)
    judged = ("luminance", "contrast", "darker", "flat", "cut off stations")
    for _ in range(40):
        form = fill(art_forms.schema(slot, now), rng)
        _, err = art_gate.check(slot, art_forms.build(slot, form), now)
        if err.startswith("it breaks the art contract"):
            assert any(w in err for w in judged), err


def test_the_rules_tell_every_number_the_gate_uses() -> None:
    now = art.default_art()
    said = {s: art_forms.rules(s, now) for s in SLOTS}
    for n in (art.VOID_MAX, art.PANEL_MAX, art.FLOOR_MAX, art.LIGHT_MIN, art.TEXT_CONTRAST):
        assert str(n) in said["palette"]
    for slot in ("tiles", "props", "decor"):  # the names a drawing may use
        assert all(c in said[slot] for c in now.palette.colors)
    assert str(art.MAX_AMBIENT) in said["decor"]
    # the whole prompt has to leave room for the reply in an 8192-token context
    assert max(len(t) for t in said.values()) < 9000


def test_decor_is_only_offered_free_cells() -> None:
    now = art.default_art()
    offered = {c for r in ROOMS for c in art_forms.free_cells("decor", r, now)}
    taken = keep_clear() | {s for b in now.idle.beats for s in b.spots}
    assert offered and not offered & {f"{x},{y}" for x, y in taken}


def _step(op: str, x: int, y: int, w: int, h: int, color: int) -> dict[str, Any]:
    return {"op": op, "x": x, "y": y, "w": w, "h": h, "color": color}


def test_a_box_over_everything_is_the_ground_not_the_last_word() -> None:
    small, whole = _step("rect", 1, 1, 2, 2, 1), _step("rect", 0, 0, 4, 4, 2)
    assert paint(4, 4, [small, whole], "0", 3) == ["2222", "2112", "2112", "2222"]


def test_a_refused_tile_is_told_how_far_off_it_is() -> None:
    now = art.default_art()
    plain = now.tiles.wall.model_dump()
    plain["rows"] = ["01" * 7] * 14
    _, err = art_gate.check("tiles", {"wall": plain}, now)
    shades = texture(now.tiles.wall)[0]
    assert "2 colours" in err and f"at least {shades}" in err and "1 different rows" in err
    plain["rows"] = ["0" * 14] * 14
    _, err = art_gate.check("tiles", {"wall": plain}, now)
    assert "one flat colour" in err and "input_value" not in err and "type=" not in err


@pytest.mark.parametrize("slot", SLOTS)
def test_only_what_a_part_can_do_can_be_asked(slot: str) -> None:
    now = art.default_art()
    where = art_forms.targets(slot, now)
    real = {
        "palette": set(now.palette.colors),
        "tiles": {*ROOMS, "wall"},
        "props": set(now.props.props),
    }.get(slot, set(ROOMS))
    assert set(where) == real
    ask = fill(art_forms.request(slot, now), random.Random(3))
    assert set(ask["where"]) <= real and ask["change"] in art_forms.CHANGES[slot]


def _size(data: bytes) -> tuple[int, int]:
    assert data.startswith(b"\x89PNG")
    w, h = struct.unpack(">II", data[16:24])
    start = data.index(b"IDAT") + 4
    n = struct.unpack(">I", data[start - 8 : start - 4])[0]
    assert len(zlib.decompress(data[start : start + n])) == h * (3 * w + 1)
    return w, h


def test_pictures_show_what_changed() -> None:
    now = art.default_art()
    assert art_picture.compare("tiles", now, now) is None
    assert art_picture.compare("idle", now, now) is None
    w, h = _size(art_picture.floor(now))
    assert w > h > 300
    new = now.model_copy(deep=True)
    new.props.props["beacon"] = next(iter(now.props.props.values()))
    seen = art_picture.compare("props", now, new)
    assert seen and seen[1] == (
        "in the top row, from left to right: beacon (candidate, which alone has it). "
        "Below, small: the rest of the set"
    )
    _size(seen[0])
