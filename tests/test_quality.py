"""The quality agent: stack principles on worker code, and the art no-regression gate."""

from __future__ import annotations

import json
from pathlib import Path

from colony.floor import art
from colony.logs import EventLog
from colony.quality import Quality, art_regressions, principles, score
from colony.schemas import Result, Role, TaskSpec
from colony.store import Store

FIX = Path(__file__).parent / "fixtures" / "regressions"

CLEAN = '''def to_roman(n: int) -> str:
    """Roman numeral for n."""
    if not 0 < n < 4000:
        raise ValueError(n)
    return "I" * n
'''

MESSY = """counter = 0


def bump(x):
    global counter
    try:
        counter += x
    except Exception:
        pass
    print(counter)  # TODO remove
"""


def test_clean_code_meets_the_principles() -> None:
    assert principles(CLEAN) == []
    assert score([]) == 10


def test_messy_code_is_named_principle_by_principle() -> None:
    issues = principles(MESSY)
    for needle in ("not fully typed", "global", "swallows every error", "print()", "TODO"):
        assert any(needle in i for i in issues), needle
    assert score(issues) == 0
    assert principles("def broken(:\n") == ["does not parse: invalid syntax"]


def test_default_art_is_not_a_regression_of_itself() -> None:
    a = art.load(Path("does-not-exist"))
    assert art_regressions(a, a) == []


def test_run1_grey_palette_is_caught() -> None:
    """Run 1 adopted this (scored 9/10 by the text-only reviewer). The panel is now also
    rejected by the contract, so build the candidate without validation to check colour."""
    a = art.load(Path("does-not-exist"))
    colors = json.loads((FIX / "palette_run1.json").read_text())["colors"]
    grey = a.model_copy(update={"palette": a.palette.model_copy(update={"colors": colors})})
    worse = art_regressions(a, grey)
    assert any("turns grey" in w for w in worse)
    assert any("loses colour" in w for w in worse)


def test_run3_flat_wall_is_caught() -> None:
    a = art.load(Path("does-not-exist"))
    tiles = json.loads((FIX / "tiles_run3.json").read_text())
    flat = art.Art.model_validate({**a.model_dump(), "tiles": tiles})
    assert any("wall goes flat" in w for w in art_regressions(a, flat))


def test_quality_reviews_each_finished_job_once(
    tmp_path: Path, log: EventLog, store: Store
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "bump.py").write_text(MESSY)
    (ws / "test_bump.py").write_text("def test_x(): pass\n")  # tests aren't judged
    tid = store.start(TaskSpec(role=Role.MANAGER, title="job: bump", instructions="x"), "w")
    store.complete(
        tid, "w", Result(task_id=tid, ok=True, output=json.dumps({"workspace": str(ws)}))
    )
    log.emit("worker.finished", task_id=tid, stage="done")
    q = Quality(store, log)
    [r] = q.tick(0.0)
    assert r["score"] == 0 and all(i.startswith("bump.py") for i in r["issues"])
    assert store.inbox(Role.MANAGER)
    assert q.tick(0.0) == []


def test_furniture_that_loses_its_drawing_is_a_regression() -> None:
    base = art.default_art()
    # Adopted on Dec 19 with a score of 9: the workbench had become a single line.
    lost = json.loads((FIX / "props-blank-workbench.json").read_text(encoding="utf-8"))
    worse = art_regressions(base, art.combine({"props": lost}))
    assert [w for w in worse if w.startswith("workbench")] and len(worse) == 1
    # What a model fills in when only the shape of the data is checked: solid squares.
    props = base.model_dump()["props"]
    for p in props["props"].values():
        p["sprite"]["rows"] = ["0" * 14] * 14
    assert any(w.startswith("stove") for w in art_regressions(base, art.combine({"props": props})))
    # Dropping furniture is caught too, even when it isn't placed anywhere.
    more = base.model_dump()["props"]
    more["props"]["rug"] = more["props"]["crate"]
    assert art_regressions(art.combine({"props": more}), base) == ["rug is gone"]


def test_a_floor_tile_must_stay_dark() -> None:
    """A grid of light blocks once beat a dark metal floor, for its contrast."""
    now = art.default_art()
    grid = art.Sprite(
        ramp=["floor_edge", "floor", "floor_alt", "iron_light"],
        rows=["03330333033301", "03330333033302", "03330333033300", "00000000000001"] * 3
        + ["03330333033320", "10000200001000"],
    )
    floors = {**now.tiles.floors, "workshop": grid}
    tiles = now.tiles.model_copy(update={"floors": floors})
    bright = now.model_copy(update={"tiles": tiles})
    assert any("workshop floor is too bright" in w for w in art_regressions(now, bright))
    assert not any("too bright" in w for w in art_regressions(bright, bright))


def test_three_colours_with_detail_are_not_flat() -> None:
    now = art.default_art()
    four = art.Sprite(ramp=["floor_edge", "floor", "floor_alt", "wall"], rows=_noise(4))
    three = art.Sprite(ramp=["floor_edge", "floor", "floor_alt"], rows=_noise(3))
    two = art.Sprite(ramp=["floor_edge", "floor"], rows=_noise(2))

    def floor(s: art.Sprite) -> art.Art:
        tiles = now.tiles.model_copy(update={"floors": {**now.tiles.floors, "workshop": s}})
        return now.model_copy(update={"tiles": tiles})

    assert art_regressions(floor(four), floor(three)) == []
    assert any("goes flat" in w for w in art_regressions(floor(four), floor(two)))


def _noise(colours: int) -> list[str]:
    return ["".join(str(art.scatter(x, y, 1) % colours) for x in range(14)) for y in range(14)]
