"""Every piece in the wardrobe fits the body, whatever it is worn with."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from colony.dashboard import wardrobe as w

PIECES = [
    *(("hair", x) for x in w.HAIR),
    *(("outfit", x) for x in w.OUTFITS),
    *(("headwear", x) for x in w.HEADWEAR),
    *(("accessories", (x,)) for x in w.ACCESSORIES),
]


@pytest.mark.parametrize(("part", "piece"), PIECES)
def test_every_piece_fits_and_shows(part: str, piece: Any) -> None:
    plain = replace(
        w.LOOKS["you"], hair="short", outfit="striped sweater", headwear="nothing", accessories=()
    )
    look: Any = replace(plain, **{part: piece})
    drawn = w.figure(look)
    assert set("".join(drawn["walk"][0])) <= {".", *drawn["palette"]}
    assert look == plain or drawn["walk"] != w.figure(plain)["walk"]
    # one step up while breathing: a tall hat mustn't lose its tip
    assert not drawn["walk"][0][0].strip(".")
    face = drawn["walk"][0][7]
    assert face.count("e") == 2  # nothing hides the eyes
