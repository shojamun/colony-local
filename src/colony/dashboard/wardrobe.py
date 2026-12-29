"""What the agents can wear, and the frames of one who wears it.

Every piece is laid over the same body, so whatever is chosen can walk, sit and wave. Dots are see
through. The letters: h hair, s skin, e eyes, c and d the outfit's two colours, p trousers, H and j
the headwear and its shade, a the accessory, g something golden, w something pale, k the outline.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from typing import Any

from colony.dashboard.sprite import outline
from colony.dashboard.walk import idle_frames, walk_frames

ABOVE, BESIDE = 3, 1  # room around the body, for a tall hat and for what is carried
BODY = [
    "..........",
    "..........",
    "..........",
    "...hhhh...",
    "..hhhhhh..",
    "...ssss...",
    "...esse...",
    "...ssss...",
    "..cccccc..",
    ".cccccccc.",
    ".s.cccc.s.",
    "...p..p...",
    "...p..p...",
]
Layer = dict[int, str]  # row -> what is laid over it

HAIR: dict[str, Layer] = {
    "short": {},
    "long": {5: "..hssssh..", 6: "..hesseh..", 7: "..hssssh.."},
    "braids": {5: "..hssssh..", 6: "..hesseh..", 7: "..hssssh..", 8: "..h....h.."},
    "bun": {2: "....hh...."},
    "curly": {2: "...hhhh...", 3: "..hhhhhh..", 5: "..hssssh.."},
    "beard": {7: "...hhhh...", 8: "....hh...."},
}
OUTFITS: dict[str, Layer] = {
    "tunic with a belt": {10: ".s.dddd.s."},
    "long robe": {9: ".cccddccc.", 10: ".s.cddc.s.", 11: "...cddc...", 12: "...cccc..."},
    "apron over a shirt": {9: ".ccddddcc.", 10: ".s.dddd.s."},
    "overalls": {
        8: "..cdccdc..",
        9: ".ccddddcc.",
        10: ".s.dddd.s.",
        11: "...d..d...",
        12: "...d..d...",
    },
    "striped sweater": {9: ".dddddddd."},
    "waistcoat over a shirt": {8: "..dcddcd..", 9: ".ddccccdd."},
    "open coat": {8: "..ccddcc..", 9: ".cccddccc.", 10: ".s.cddc.s.", 11: "...c..c..."},
    "armour": {8: "..dccccd..", 9: ".dccddccd.", 10: ".s.dddd.s."},
    "dress": {10: ".s.dddd.s.", 11: "..cccccc..", 12: "...s..s..."},
}
HEADWEAR: dict[str, Layer] = {
    "nothing": {},
    "cap": {3: "...HHHH...", 4: "..HHHHHjj."},
    "wizard hat": {1: ".....H....", 2: "....HH....", 3: "...HHHH...", 4: ".jjjjjjjj."},
    "top hat": {1: "...HHHH...", 2: "...HHHH...", 3: "...jjjj...", 4: ".HHHHHHHH."},
    "wide-brimmed hat": {2: "...HHHH...", 3: "...jjjj...", 4: ".HHHHHHHH."},
    "woolly hat": {2: "....jj....", 3: "...HHHH...", 4: "..jHjHjH.."},
    "hood": {
        2: "...HHHH...",
        3: "..HHHHHH..",
        4: "..HHHHHH..",
        5: "..HssssH..",
        6: "..HesseH..",
        7: "..HssssH..",
    },
    "crown": {2: "..H.HH.H..", 3: "..HHHHHH.."},
    "headband": {4: "..HHHHHH.."},
    "beret": {2: "...HHHH...", 3: "..HHHHHHH."},
    "flower wreath": {3: "..HgHgHg.."},
    "horned helmet": {2: ".w......w.", 3: ".wHHHHHHw.", 4: "..HjHHjH.."},
    "headphones": {3: "..HHHHHH..", 4: "..HhhhhH..", 5: "..HssssH.."},
}
ACCESSORIES: dict[str, Layer] = {
    "glasses": {6: "..aeaaea.."},
    "scarf": {8: "..aaaaaa..", 9: "......a..."},
    "satchel": {8: "......a...", 9: "....aa....", 10: "...aa....."},
    "cape": {8: ".a......a.", 9: "a........a", 10: "a........a", 11: ".a......a."},
    "lantern": {10: ".........a", 11: ".........g"},
    "feather": {1: "........a.", 2: ".......a..", 3: ".......a.."},
    "bow tie": {8: "....aa...."},
    "amulet": {8: "...a..a...", 9: "....gg...."},
    "flower on the chest": {8: "......a..."},
    "staff": {4: ".........g", **dict.fromkeys(range(5, 12), ".........a")},
    "book under the arm": {9: "........aa", 10: "........aa"},
    "tool belt": {10: "...agag..."},
    "earrings": {7: "..g....g.."},
}
COLOURS = {
    "red": "#c8443c",
    "orange": "#e08a3c",
    "gold": "#e2b04a",
    "yellow": "#f0e07a",
    "green": "#5fae5a",
    "moss": "#7d8f4e",
    "teal": "#3fa796",
    "sky": "#7fc4e8",
    "blue": "#4a78c8",
    "navy": "#3a4878",
    "purple": "#8a62c0",
    "plum": "#94406e",
    "pink": "#e58aa8",
    "cream": "#eadfc4",
    "white": "#f4f4f8",
    "grey": "#8f93a6",
    "brown": "#8a5a3a",
    "black": "#434356",
}


@dataclass(frozen=True)
class Look:
    says: str  # their own words
    hair: str
    hair_colour: str
    outfit: str
    colour: str
    second_colour: str
    headwear: str
    headwear_colour: str
    accessories: tuple[str, ...]
    accessory_colour: str


def _chosen() -> dict[str, Look]:
    """What each of them picked. There were only a few of every piece, so no two look the same."""
    raw = files("colony").joinpath("dashboard/looks.json").read_text(encoding="utf-8")
    return {
        name: Look(**{**look, "accessories": tuple(look["accessories"])})
        for name, look in json.loads(raw).items()
    }


LOOKS = _chosen()


def _shade(colour: str) -> str:
    return "#" + "".join(f"{int(colour[i : i + 2], 16) * 7 // 10:02x}" for i in (1, 3, 5))


def _dressed(look: Look) -> list[str]:
    rows = list(BODY)
    worn = [HAIR[look.hair], OUTFITS[look.outfit], HEADWEAR[look.headwear]]
    for layer in [*worn, *(ACCESSORIES[a] for a in look.accessories)]:
        for y, over in layer.items():
            rows[y] = "".join(
                new if new != "." else old for old, new in zip(rows[y], over, strict=True)
            )
    return rows


@lru_cache(maxsize=64)
def figure(look: Look) -> dict[str, Any]:
    """The frames as rows of letters, what the letters mean, and where the first one goes."""
    rows, hat = _dressed(look), COLOURS[look.headwear_colour]
    return {
        "walk": [outline(f, "k") for f in walk_frames(rows)],
        "idle": [outline(f, "k") for f in idle_frames(rows)],
        "at": [-BESIDE, -ABOVE],
        "says": look.says,
        "palette": {
            "h": COLOURS[look.hair_colour],
            "s": "#f2c9a0",
            "e": "#1d1d29",
            "c": COLOURS[look.colour],
            "d": COLOURS[look.second_colour],
            "p": "#4a4a63",
            "H": hat,
            "j": _shade(hat),
            "a": COLOURS[look.accessory_colour],
            "g": "#ffd36b",
            "w": "#e8e4d8",
            "k": "#14141c",
        },
    }
