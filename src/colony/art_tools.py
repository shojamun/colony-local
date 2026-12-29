"""Colony's dashboard as a client of the art team (`colony.studio`).

A tile or a prop becomes an order: what it is, its size, our colours, and the set it belongs to.
What is found, or found and drawn on, comes back as art data. Drawing from nothing uses
the dashboard's own forms (`art_forms`), which know its rules; so do palette, decor and idle.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from colony import art_forms, art_picture
from colony.art_direction import Assignment, draft
from colony.floor import art
from colony.logs import EventLog
from colony.studio import pictures, team
from colony.studio.desk import Desk
from colony.studio.library import Library
from colony.studio.team import Order, Piece

ORDERED = {"tiles": "tile", "props": "object"}  # what the art team can be asked for


@dataclass(frozen=True)
class Draft:
    """One attempt at an assignment."""

    tool: str
    data: dict[str, Any]  # art data for the gate
    idea: str
    form: dict[str, Any]
    piece: Piece | None = None


def order(task: Assignment, theme: str, current: art.Art) -> Order | None:
    """The assignment as an order for the art team, if it is about one tile or prop."""
    kind, where = ORDERED.get(task.slot), task.where
    if kind is None or not where:
        return None
    what = f"{task.text()}\nThe theme of this round: {theme}"
    palette = current.palette.colors
    if kind == "tile":
        n = art.TILE_PX
        name = "a wall" if where == "wall" else f"the floor of the {where}"
        dark = "" if where == "wall" else " It must stay dark."
        return Order(what + dark, name, kind, n, n, palette)
    # no wider than what stands there now, or about one floor tile
    now = len(current.props.props[where].sprite.rows[0])
    return Order(what, where.replace("_", " "), kind, max(art.TILE_PX + 2, now), 28, palette)


def direct(
    desk: Desk, task: Assignment, theme: str, current: art.Art, log: EventLog | None = None
) -> tuple[str, Order | None]:
    """The art director's choice of tool, with the briefed order."""
    wanted = order(task, theme, current)
    if wanted is None:
        return "draw", None
    picture = pictures.png(art_picture.around(task.slot, current, set()))
    return team.direct(desk, wanted, picture, f"the {task.slot} in use now", log)


def make(
    desk: Desk,
    task: Assignment,
    theme: str,
    current: art.Art,
    library: Library,
    tool: str,
    wanted: Order | None,
    feedback: str = "",
    last: Draft | None = None,
    log: EventLog | None = None,
) -> Draft | None:
    """A draft made with that tool; None when a reply was cut off."""
    if wanted is not None and tool != "draw":
        before = last.piece if last else None
        piece = team.make(desk, wanted, tool, library, feedback, before, log)
        if piece is None:
            return None
        data = art_forms.place(task.slot, task.where, piece.sprite, current)
        return Draft(piece.tool, data, piece.idea, piece.form, piece)
    if wanted is not None and wanted.brief:
        feedback = f"The art director says: {wanted.brief}\n{feedback}"
    form = draft(desk, task, theme, current, feedback, last.form if last else None, log)
    if form is None:
        return None
    return Draft("draw", art_forms.build(task.slot, form), str(form.get("idea", "")), form)
