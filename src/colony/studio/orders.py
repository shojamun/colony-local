"""Orders from outside: reading one, and handing over the files."""

from __future__ import annotations

import json
import re
from pathlib import Path

from colony.studio import pixels
from colony.studio.desk import Desk
from colony.studio.library import Library
from colony.studio.team import Order, commission

LARGEST = 64  # pixels a side


def parse(what: str, name: str | None, kind: str, size: str, palette: str) -> Order:
    """ValueError says what is wrong with the order."""
    m = re.fullmatch(r"(\d+)x(\d+)", size.lower())
    if not m or not all(8 <= int(v) <= LARGEST for v in m.groups()):
        raise ValueError(f"the size is like 32x32, from 8 to {LARGEST} a side: {size}")
    colours = {}
    for part in filter(None, (p.strip() for p in palette.split(","))):
        label, _, colour = part.rpartition("=")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", colour):
            raise ValueError(f"a colour is like wood=#6b4a2f: {part}")
        colours[label.strip() or colour.lower()] = colour.lower()
    if not what.strip():
        raise ValueError("say what to make")
    return Order(what.strip(), (name or what).strip(), kind, int(m[1]), int(m[2]), colours)


def deliver(
    desk: Desk, order: Order, library: Library, folder: Path, tool: str | None = None
) -> tuple[bool, str]:
    """Runs the order and writes the picture, a large preview, and where it came from."""
    done = commission(desk, order, library, tool)
    if done.result is None or done.draft is None:
        return False, f"Not delivered: {done.report}"
    folder.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^a-z0-9]+", "-", order.name.lower())[:24].strip("-") or "piece"
    n = 1
    while (folder / f"{stem}-{n}.png").exists():  # never over an earlier delivery
        n += 1
    px = pixels.filling(pixels.drawn(done.result, order.palette), order.width, order.height)
    path = folder / f"{stem}-{n}.png"
    path.write_bytes(pixels.write_png(px))
    path.with_name(f"{stem}-{n}-large.png").write_bytes(pixels.write_png(pixels.enlarge(px, 10)))
    about = {
        "order": order.text(),
        "made_by": done.draft.tool,
        "idea": done.draft.idea,
        "review": done.report,
        "drafts": done.drafts,
        "found": done.draft.source,
    }
    path.with_suffix(".json").write_text(json.dumps(about, indent=1), encoding="utf-8")
    return True, f"{path}\n{done.report}"
