"""The quality agent: checks finished work against the stack principles (gstack, pstack,
tstack), and keeps art from getting worse.

Two parts, both code (cheap enough to run on every job):

- `principles(code)`: the pstack short form, as checks on a worker's module. Smallest
  change (module and function size), fix root causes (no swallowed errors, no TODO left),
  validate at boundaries and trust types inside (typed public functions), no debugging
  leftovers (print), no hidden state (global).
- `art_regressions(current, candidate)`: the no-regression gate. The text-only reviewer
  scored a greyscale palette and a flat striped wall 9/10, so adoption now also needs the
  candidate not to lose colour, texture, light or life compared with the art in use.

`Quality` runs nonstop with the other staff: it reviews every finished job once, records a
score, and tells management when work falls short.
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from math import ceil
from pathlib import Path
from typing import Any

from colony.floor import art
from colony.floor.art import Sprite, _hsv
from colony.logs import EventLog, read_since
from colony.schemas import Message, Role
from colony.store import Store

MAX_MODULE_LINES = 300
MAX_FUNCTION_LINES = 60


def principles(code: str) -> list[str]:
    """Where a module breaks the stack principles. Empty means it meets them."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"does not parse: {exc.msg}"]
    out: list[str] = []
    lines = len(code.splitlines())
    if lines > MAX_MODULE_LINES:
        out.append(f"smallest change: module is {lines} lines (limit {MAX_MODULE_LINES})")
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            size = (node.end_lineno or node.lineno) - node.lineno + 1
            if size > MAX_FUNCTION_LINES:
                out.append(f"smallest change: {node.name}() is {size} lines")
            public = not node.name.startswith("_") and node.col_offset == 0
            args = [a for a in node.args.args if a.arg not in ("self", "cls")]
            if public and (node.returns is None or any(a.annotation is None for a in args)):
                out.append(f"validate at boundaries: public {node.name}() is not fully typed")
        elif isinstance(node, ast.ExceptHandler):
            broad = node.type is None or (
                isinstance(node.type, ast.Name) and node.type.id in ("Exception", "BaseException")
            )
            if broad and all(isinstance(s, ast.Pass | ast.Expr) for s in node.body):
                out.append(f"fix root causes: line {node.lineno} swallows every error")
        elif isinstance(node, ast.Global):
            out.append(f"no hidden state: line {node.lineno} uses global")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "print"
        ):
            out.append(f"no debugging leftovers: print() on line {node.lineno}")
    if "TODO" in code or "FIXME" in code:
        out.append("fix root causes: a TODO or FIXME is left in")
    return out


def score(issues: list[str]) -> int:
    return max(0, 10 - 2 * len(issues))


# --- art: never adopt something worse than what is in use -----------------------------


# What a candidate may lose; art_forms.rules quotes these to the agents that draw.
TILE_LIGHT = 0.04  # mean luminance a floor may reach: twice the brightest of the first ones
TILE_COLOURS = 3
KEEP_TEXTURE = 0.75  # of a tile's distinct rows and columns
KEEP_DRAWING = 0.5  # of a prop's colours and filled area
MORE_GREYS = 1
SATURATION_DROP = 0.05


def palette_stats(c: dict[str, str]) -> dict[str, float]:
    hsv = [_hsv(v) for v in c.values()]
    return {
        "greys": sum(1 for h in hsv if h[1] < 0.08),
        "saturation": sum(h[1] for h in hsv) / len(hsv),
        "hues": len({int(h[0] // 30) for h in hsv if h[1] >= 0.2}),
    }


def texture(s: Sprite) -> tuple[int, int, int]:
    """(shades used, distinct rows, distinct columns): a flat or striped tile scores low."""
    cols = ["".join(r[i] for r in s.rows) for i in range(len(s.rows[0]))]
    return len(set("".join(s.rows))), len(set(s.rows)), len(set(cols))


def texture_needed(now: Sprite) -> tuple[int, int]:
    """(colours, different rows + columns) a tile needs to replace `now`. Three colours are
    enough to draw with: one short of four, drafts full of detail were refused as flat."""
    shades, rows, cols = texture(now)
    return min(shades, TILE_COLOURS), ceil(KEEP_TEXTURE * (rows + cols))


def _flatter(now: Sprite, cand: Sprite) -> bool:
    (shades, rows, cols), (need, lines) = texture(cand), texture_needed(now)
    return shades < need or rows + cols < lines


def brightness(s: Sprite, colors: dict[str, str]) -> float:
    """Mean luminance of what the sprite shows."""
    ramp = [art.luminance(colors.get(c, c)) for c in s.ramp]
    px = [ramp[int(c)] for r in s.rows for c in r if c != "."]
    return sum(px) / len(px)


def _how_flat(now: Sprite, cand: Sprite) -> str:
    (need, lines), (has, rows, cols) = texture_needed(now), texture(cand)
    return (
        f"it has {has} colours, {rows} different rows and {cols} different columns; it needs at "
        f"least {need} colours and {lines} different rows + columns"
    )


def sprite_look(s: Sprite) -> tuple[int, float]:
    """(colours used, share of the sprite that is filled in)."""
    px = "".join(s.rows)
    solid = px.replace(".", "")
    return len(set(solid)), len(solid) / len(px)


def _emptier(now: Sprite, cand: Sprite) -> bool:
    """Lost its drawing: less than half the shades, or less than half as much filled in."""
    a, b = sprite_look(now), sprite_look(cand)
    return b[0] < KEEP_DRAWING * a[0] or b[1] < KEEP_DRAWING * a[1]


def art_regressions(current: art.Art, candidate: art.Art) -> list[str]:
    """What the candidate loses compared with the art in use. Empty means no regression."""
    out: list[str] = []
    p0, p1 = palette_stats(current.palette.colors), palette_stats(candidate.palette.colors)
    if p1["greys"] > p0["greys"] + MORE_GREYS:
        out.append(f"palette turns grey: {p0['greys']:.0f} -> {p1['greys']:.0f} grey colours")
    if p1["saturation"] < p0["saturation"] - SATURATION_DROP:
        out.append(
            f"palette loses colour: saturation {p0['saturation']:.2f} -> {p1['saturation']:.2f}"
        )
    if p1["hues"] < p0["hues"]:
        out.append(f"palette loses hues: {p0['hues']:.0f} -> {p1['hues']:.0f} hue families")
    if _flatter(current.tiles.wall, candidate.tiles.wall):
        out.append("wall goes flat: " + _how_flat(current.tiles.wall, candidate.tiles.wall))
    for room, tile in candidate.tiles.floors.items():
        if room in current.tiles.floors and _flatter(current.tiles.floors[room], tile):
            out.append(f"{room} floor goes flat: " + _how_flat(current.tiles.floors[room], tile))
    for room, tile in candidate.tiles.floors.items():
        lit = brightness(tile, candidate.palette.colors)
        was = brightness(current.tiles.floors[room], current.palette.colors)
        if lit > max(was, TILE_LIGHT):
            out.append(
                f"{room} floor is too bright: mean luminance {lit:.2f}, at most {TILE_LIGHT}; "
                "use light colours for small details only"
            )
    for name, prop in current.props.props.items():
        new = candidate.props.props.get(name)
        if new is None:
            out.append(f"{name} is gone")
        elif _emptier(prop.sprite, new.sprite):
            out.append(f"{name} loses its drawing: it is nearly blank or one flat colour")
    m0, m1 = art.metrics(current), art.metrics(candidate)
    for room, n in m0["decor"]["lights_per_room"].items():
        if n and not m1["decor"]["lights_per_room"].get(room):
            out.append(f"{room} loses all its lights")
    if len(m1["decor"]["ambient"]) < len(m0["decor"]["ambient"]):
        out.append("fewer ambient effects")
    if len(m1["idle"]["poses"]) < len(m0["idle"]["poses"]):
        out.append("fewer idle poses")
    return out


# --- the always-on agent ----------------------------------------------------------------


LOOK_BACK_S = 6 * 3600.0  # finished jobs it may have missed while Colony was off


@dataclass
class Quality:
    store: Store
    log: EventLog

    def tick(self, now: float) -> list[dict[str, Any]]:
        seen = set(json.loads(self.store.kv_get("quality:seen") or "[]"))
        out = []
        for e in read_since(self.log.path, now - LOOK_BACK_S):
            if e.get("event") != "worker.finished" or e.get("stage") != "done":
                continue
            tid = str(e.get("task_id"))
            if tid in seen:
                continue
            seen.add(tid)
            review = self.review(tid)
            if review:
                out.append(review)
        self.store.kv_set("quality:seen", json.dumps(sorted(seen)[-500:]))
        return out

    def review(self, task_id: str) -> dict[str, Any] | None:
        rec = self.store.get(task_id)
        if rec is None or rec.result is None:
            return None
        try:
            ws = Path(json.loads(rec.result.output)["workspace"])
        except (ValueError, KeyError, TypeError):
            return None
        files = [p for p in ws.glob("*.py") if not p.name.startswith(("test_", "_"))]
        if not files:
            return None
        issues = [f"{p.name}: {i}" for p in files for i in principles(p.read_text("utf-8"))]
        r = {"task_id": task_id, "job": rec.spec.title, "score": score(issues), "issues": issues}
        self.log.emit(
            "quality.review",
            agent="quality",
            task_id=task_id,
            job=rec.spec.title,
            score=score(issues),
            issues=issues[:10],
        )
        if issues:
            self.store.post(
                Message(kind="note", sender=Role.QUALITY, recipient=Role.MANAGER, body=r)
            )
        return r
