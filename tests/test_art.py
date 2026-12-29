from __future__ import annotations

import json
from pathlib import Path

import pytest

from colony.floor import art
from colony.floor.layout import STATIONS, fixtures, keep_clear


def _with(slot: str, **change: object) -> dict[str, object]:
    return {**getattr(art.default_art(), slot).model_dump(), **change}


def test_default_art_is_valid_and_leaves_every_station_reachable() -> None:
    a = art.default_art()
    assert art.unreachable(frozenset((p.x, p.y) for p in a.decor.placements)) == set()
    assert set(a.tiles.floors) == {"workshop", "management", "system", "breakroom"}


def test_fixtures_sit_north_of_their_station() -> None:
    for name, (x, y) in STATIONS.items():
        assert (x, y - 1) in fixtures(), name


@pytest.mark.parametrize(
    ("slot", "change", "message"),
    [
        ("palette", {"colors": {**art.default_palette().colors, "void": "#808080"}}, "near black"),
        ("palette", {"colors": {**art.default_palette().colors, "text": "#1a1a1a"}}, "contrast"),
        ("palette", {"colors": {"void": "#000000"}}, "missing"),
        ("decor", {"placements": [{"prop": "lamp", "x": 3, "y": 2}]}, "blocks a station"),
        ("decor", {"placements": [{"prop": "lamp", "x": 0, "y": 0}]}, "not inside a room"),
        ("decor", {"placements": [{"prop": "lamp", "x": 2, "y": 2}] * 2}, "two props"),
    ],
)
def test_contract_rejects(slot: str, change: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        art.validate(slot, _with(slot, **change))


def test_props_must_not_wall_off_a_station() -> None:
    # Box in the efficiency desk (11, 12): its furniture is north, so close the other sides.
    ring = [(10, 12), (12, 12), (11, 13)]
    assert not set(ring) & keep_clear()
    placements = [{"prop": "crate", "x": x, "y": y} for x, y in ring]
    with pytest.raises(ValueError, match="cut off"):
        art.validate("decor", _with("decor", placements=placements))


def test_cross_slot_checks() -> None:
    base = art.default_art().model_dump()
    base["decor"]["placements"].append({"prop": "throne", "x": 6, "y": 6})
    with pytest.raises(ValueError, match="throne"):
        art.Art.model_validate(base)
    base = art.default_art().model_dump()
    base["props"]["props"]["lamp"]["light"]["color"] = "moonbeam"
    with pytest.raises(ValueError, match="moonbeam"):
        art.Art.model_validate(base)


def test_load_uses_adopted_slots_and_skips_broken_ones(tmp_path: Path) -> None:
    pal = art.default_palette().model_dump()
    pal["colors"]["accent"] = "#ff4fa0"
    (tmp_path / "palette.json").write_text(json.dumps(pal), encoding="utf-8")
    (tmp_path / "decor.json").write_text('{"placements": "nonsense"}', encoding="utf-8")
    loaded = art.load(tmp_path)
    assert loaded.palette.colors["accent"] == "#ff4fa0"
    assert loaded.decor == art.default_decor()
    assert art.adopted_slots(tmp_path) == ["palette", "decor"]


def test_metrics_describe_the_art() -> None:
    m = art.metrics(art.default_art())
    assert m["palette"]["text_contrast"] >= 7
    assert sum(m["decor"]["props_per_room"].values()) == len(art.default_decor().placements)


def test_panel_must_stay_dark() -> None:
    colours = {**art.default_palette().colors, "panel": "#ffffff", "text": "#000000"}
    with pytest.raises(ValueError, match="panel must be dark"):
        art.validate("palette", {"colors": colours})


def test_metrics_measure_colour() -> None:
    m = art.metrics(art.default_art())["palette"]
    assert m["grey_colours"] <= 2
    assert m["hue_families"] >= 4
    assert 0 < m["mean_saturation"] < 1
