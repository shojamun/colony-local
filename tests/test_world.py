"""The wing: its data must fit the rooms, the art contract's shapes and the page that uses it."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from colony.api import create_app
from colony.budget import ClaudeBudget
from colony.dashboard import scene as dash
from colony.dashboard.route import route
from colony.floor import art, layout, world
from colony.logs import EventLog
from colony.store import Store

STATIC = Path(dash.__file__).parent / "static"
PLACED = [(room, *p) for room, ps in world.PLACEMENTS.items() for p in ps]


def test_the_wing_keeps_the_four_rooms_where_the_art_contract_has_them() -> None:
    assert set(world.WING) == set(world.ROOMS) - set(layout.ROOMS) == set(world.PLACEMENTS)
    assert {k: world.ROOMS[k] for k in layout.ROOMS} == layout.ROOMS
    for x, y in ((x, y) for y in range(layout.H - 1) for x in range(layout.W - 1)):
        assert world.GRID[y][x] == layout.GRID[y][x], (x, y)


def test_furniture_stands_in_its_room_and_out_of_the_way() -> None:
    cells = [(x, y) for _, _, x, y in PLACED]
    assert len(set(cells)) == len(cells)
    taken = set(world.STATIONS.values()) | set(world.fixtures())
    for x, y in world.DOORS:
        taken |= {(x, y), (x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)}
    for room, prop, x, y in PLACED:
        assert world.room_of(x, y) == room, (prop, x, y)
        assert (x, y) not in taken, (prop, x, y)


def test_every_place_can_be_reached_with_all_furniture_in() -> None:
    a = art.default_art()
    solid = {(p.x, p.y) for p in a.decor.placements} | {(x, y) for _, _, x, y in PLACED}
    solid |= set(world.fixtures())
    grid = [
        "".join("#" if (x, y) in solid else c for x, c in enumerate(row))
        for y, row in enumerate(world.GRID)
    ]
    spots = [s for b in world.BEATS for s in b["spots"]]
    for goal in [*world.STATIONS.values(), *world.DOORS, *spots]:
        assert route(grid, world.STATIONS["workbench_1"], goal), goal


def test_drawings_fit_the_contract_and_any_palette() -> None:
    d = world.data()
    sprites = [art.Sprite.model_validate(s) for s in d["floors"].values()]
    props = {k: art.Prop.model_validate(p) for k, p in d["props"].items()}
    assert {p["prop"] for p in d["placements"]} <= set(props)
    assert set(d["floors"]) == set(d["tint"]) == {b["room"] for b in d["beats"]} == set(world.WING)
    assert {len(s.rows) for s in sprites} == {len(s.rows[0]) for s in sprites} == {art.TILE_PX}
    colours = {c for s in [*sprites, *(p.sprite for p in props.values())] for c in s.ramp}
    colours |= {p.light.color for p in props.values() if p.light}
    colours |= {a["color"] for a in d["ambient"]}
    named = {c for c in colours if not c.startswith("#")}
    assert named <= set(art.PALETTE_KEYS)  # only names every palette has to define


def test_management_may_not_block_the_doors_to_the_wing() -> None:
    d = art.default_decor().model_dump()
    ring = [{"prop": "crate", "x": x, "y": y} for x, y in ((28, 12), (29, 11), (29, 13))]
    with pytest.raises(ValueError, match="cut off"):
        art.validate("decor", {**d, "placements": ring})
    with pytest.raises(ValueError, match="or a door"):
        art.validate("decor", {**d, "placements": [{"prop": "crate", "x": 7, "y": 15}]})


def test_everything_in_the_world_reacts() -> None:
    js = (STATIC / "play.js").read_text("utf-8")
    uses = set(re.findall(r"\b(\w+):\[\"", js[js.index("const USES") : js.index("const RATTLE")]))
    drawn = set(world.data()["props"]) | set(art.default_props().props)
    assert drawn - uses == {"barrel", "crate"}  # these rattle
    roles = set(re.findall(r"\b(\w+):\[\"", js[js.index("const ROLES") : js.index("const IDLE")]))
    assert roles == {*layout.TEAM, *layout.STAFF}


@pytest.mark.parametrize("name", ["world", "play", "chat"])
def test_scripts_are_served_and_parse(name: str, tmp_path: Path) -> None:
    store = Store(tmp_path / "c.db")
    app = create_app(store, ClaudeBudget(store), EventLog(tmp_path / "logs" / "e.jsonl"))
    with TestClient(app) as c:
        got = c.get(f"/dashboard/{name}.js")
        assert got.status_code == 200 and got.headers["content-type"].startswith("text/javascript")
        assert f'src="/dashboard/{name}.js"' in c.get("/dashboard").text
        assert c.get("/dashboard/index.js").status_code == 422
        assert set(c.get("/dashboard/assets").json()["world"]["floors"]) == set(world.WING)
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    run = subprocess.run(
        [node, "--check", str(STATIC / f"{name}.js")], capture_output=True, text=True, check=False
    )
    assert run.returncode == 0, run.stderr
