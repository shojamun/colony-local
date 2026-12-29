"""Who says what when Colony works on the dashboard's art. It runs like a small company:

    strategy   the manager sees the floor and one line per slot, and sets what matters now:
               a theme, and an assignment (objective, done when) for the slots worth changing
    draft      a worker fills in the slot's form (`art_forms`) for one assignment
    review     the art director looks at the draft beside the art in use, and either sends it
               up or sends it back with what to fix; one line goes to the manager
    critique   the best-practice reviewer, who had no part in the work, has the last word

Each is one prompt and one model call. Every level reads what it decides on and no more: the
manager never sees drawing steps, and the worker never sees other slots' troubles. `planner`
decides who speaks when.
"""

from __future__ import annotations

from typing import Any, get_args

from pydantic import BaseModel, Field, ValidationError

from colony import art_forms, art_picture
from colony.floor import art
from colony.logs import EventLog
from colony.models import ModelClient
from colony.studio.desk import Desk, Review, compact, form
from colony.studio.team import in_words, judge

_PLACE = """Colony is a team of AI agents shown on a pixel-art dashboard: four dark rooms
(workshop, management, system, breakroom) lit by lamps and machines. The look we want:

{goal}
"""


def desk(client: ModelClient, log: EventLog, goal: str, model: str) -> Desk:
    return Desk(client, log, _PLACE.format(goal=goal), model)


# --- the manager ------------------------------------------------------------------------------


class Assignment(BaseModel):
    slot: str
    objective: str = Field(min_length=1, max_length=300)
    where: str = ""  # the tile, prop or room it is about
    done_when: str = Field(default="", max_length=300)

    def text(self) -> str:
        done = f"\nDone when: {self.done_when}" if self.done_when else ""
        return f"Objective: {self.objective}{done}"


class Strategy(BaseModel):
    theme: str = Field(default="", max_length=300)
    assignments: list[Assignment]


# What an assignment can change, and so what may be asked for. Not told, the manager ordered a
# "thick haze" from the slot that only has dots, and the lead sent every draft back for it.
WHAT = {
    "palette": "the named colours that props, tiles, lights and particles share; it can shift "
    "hue, warmth and brightness, not shapes",
    "tiles": f"the floor tile of each room and the wall; each is {art.TILE_PX}x{art.TILE_PX} "
    "pixels of simple shapes, repeated everywhere, so nothing in it can be unique or fine",
    "props": "drawings of the furniture and machines in use, each under 28x28 pixels, so a few "
    "bold shapes and colours, no fine texture; and the light each gives off",
    "decor": "which of the existing props stand where, drifting particles (small separate "
    "dots, no fog or haze), overall darkness, and a tint per room",
    "idle": "where agents go when idle, and their poses there and at work, but no objects; the "
    "only poses are " + ", ".join(get_args(art.Pose)),
}

NEW_LOOK = ("tiles", "props")  # what the art team can replace as a whole
FOCUS = 3  # most assignments a round: asked about everything, it wrote "leave as is" as one

_MANAGER = """
You are the manager. You set direction; others do the work and check it. The picture is the
floor as it is now. The parts of it you can have changed, and how each has gone lately:
{slots}
{briefing}
Decide what would improve the floor most now. Give a theme for this round, then an assignment
for each part worth changing, most important first. Leave out a part that is good enough.
An assignment is one visible change a worker can make in one go, to that part alone: "where",
the "change", and in "detail" what it should look like. Nothing outside that part changes with
it: a prop can't light the floor around it, for example.
"done_when" is one thing a reviewer can check in a picture this size. Don't repeat what was
just adopted or what failed the same way twice; ask for something else."""


def strategy(
    desk: Desk, slots: list[str], current: art.Art, reports: dict[str, str], briefing: str = ""
) -> Strategy:
    """What to work on this round. `reports` has the last word on each slot, in a line."""
    lines = "\n".join(f"- {s} ({WHAT[s]}): {reports.get(s) or 'not worked on yet'}" for s in slots)
    text = {"type": "string", "minLength": 10, "maxLength": 240}
    kinds = []
    for s in slots:
        ask = art_forms.request(s, current)["properties"]
        if s in NEW_LOOK:
            ask["change"] = {"enum": ["give it a new look", *ask["change"]["enum"]]}
        kinds.append(form({"slot": {"enum": [s]}, **ask, "done_when": text}))
    schema = {
        "type": "object",
        "properties": {
            "theme": text,
            "assignments": {
                "type": "array",
                "items": {"anyOf": kinds},
                "minItems": 1,
                "maxItems": min(FOCUS, len(slots)),
            },
        },
        "required": ["theme", "assignments"],
    }
    prompt = _MANAGER.format(
        slots=lines,
        briefing=f"\n{briefing}\n" if briefing else "",
    )
    raw = desk.ask("manager", prompt, schema, 1200, art_picture.floor(current))
    try:
        for a in (raw or {}).get("assignments", []):
            a["objective"], a["where"] = in_words(a), a["where"][0]
        plan = Strategy.model_validate(raw)
    except (ValidationError, KeyError):  # cut off: work towards the goal rather than not at all
        plan = Strategy(assignments=[])
    first = {a.slot: a for a in reversed(plan.assignments) if a.slot in slots}
    todo = [a for a in plan.assignments if first.get(a.slot) is a]
    if not todo:
        todo = [Assignment(slot=s, objective=f"Bring the {s} closer to the look.") for s in slots]
    return Strategy(theme=plan.theme, assignments=todo)


# --- the worker -------------------------------------------------------------------------------

_WORKER = """
You are a pixel artist. This round's theme: {theme}
Your assignment, for the {slot}:
{task}

{how}
{rules}
{again}
Say your idea in a sentence or two, then fill in the form. Reply with JSON only."""
DRAFT_TOKENS = 4000


def draft(
    desk: Desk,
    task: Assignment,
    theme: str,
    current: art.Art,
    feedback: str = "",
    last: dict[str, Any] | None = None,
    log: EventLog | None = None,
) -> dict[str, Any] | None:
    """One filled-in form, or None when the reply was cut off. `last` is the draft that
    `feedback` is about."""
    again = f"\n{feedback}\n" if feedback else ""
    if last is not None:
        again = f"\nYour last draft: {compact(last)}{again}Change what was asked; keep the rest.\n"
    prompt = _WORKER.format(
        theme=theme or "the look above",
        slot=task.slot,
        task=task.text(),
        how=art_forms.HOW[task.slot],
        rules=art_forms.rules(task.slot, current),
        again=again,
    )
    form = art_forms.schema(task.slot, current)
    return desk.ask("executor", prompt, form, DRAFT_TOKENS, log=log)


# --- the art director -------------------------------------------------------------------------


def review(
    desk: Desk,
    task: Assignment,
    idea: str,
    now: art.Art,
    new: art.Art,
    tool: str = "draw",
    asked: str = "",
    log: EventLog | None = None,
) -> Review:
    """The art director's look at a draft beside the art in use and the set it belongs to."""
    picture, shown = _shown(task.slot, now, new)
    where = task.where.replace("_", " ")
    name = "an office floor"
    if where and task.slot in NEW_LOOK:
        name = f"a {where}" if task.slot == "props" or where == "wall" else f"the {where}'s floor"
    limits = f"This part is {WHAT[task.slot]}. If something is beyond that, judge the rest."
    fix = art_forms.request(task.slot, now, tool)
    return judge(desk, task.text(), name, idea, shown, picture, fix, asked, limits, log)


def _shown(
    slot: str, a: art.Art, b: art.Art, names: tuple[str, str] = ("in use", "candidate")
) -> tuple[bytes | None, str]:
    """The picture to judge, and what to say about it; the data where there is no picture."""
    seen = art_picture.compare(slot, a, b, names)
    if seen:
        return seen
    one, two = (compact(getattr(x, slot).model_dump())[:2500] for x in (a, b))
    return None, f"{names[0].capitalize()}: {one}\n{names[1].capitalize()}: {two}"


# --- the reviewer -----------------------------------------------------------------------------

_CRITIC = """
You are the best-practice reviewer. Below are two versions, A and B, of the dashboard's {slot}.
One of them will be used. You had no part in making either.
{shown}
Facts about A: {a}
Facts about B: {b}
{past}
Compare the two: mood, colour, contrast, readability, variety, and whether each looks
deliberate. {fits} Score both from 1 to 10 on the same scale, and give different scores unless you
truly can't tell them apart. Then give 2-4 concrete notes on what would improve the {slot}
next, without naming A or B."""


_FITS = {
    "props": "One that people wouldn't know at once for what it is called, or that looks out of "
    "place beside the rest of the set, is the worse one, however striking.",
    "tiles": "A floor is a background: one that draws the eye away from what stands on it, or "
    "looks out of place beside the rest of the set, is the worse one.",
}


def critique(
    desk: Desk, slot: str, current: art.Art, candidate: art.Art, past: str = ""
) -> dict[str, Any]:
    """Which is better, judged blind and in both orders. The reviewer isn't told which one is
    new, and the new one has to win from the left and from the right."""
    score = {"type": "integer", "minimum": 1, "maximum": 10}
    text = {"type": "string", "maxLength": 200}
    props = {
        "compare": {"type": "string", "maxLength": 400},
        "score_a": score,
        "score_b": score,
        "notes": {"type": "array", "items": text, "minItems": 1, "maxItems": 4},
    }
    schema = {"type": "object", "properties": props, "required": list(props)}
    votes: list[tuple[int, int]] = []  # (art in use, candidate)
    notes: list[str] = []
    for a, b in ((current, candidate), (candidate, current)):
        picture, shown = _shown(slot, a, b, ("A", "B"))
        prompt = _CRITIC.format(
            slot=slot,
            shown=f"The picture shows {shown}." if picture else shown,
            a=compact(art.metrics(a)[slot]),
            b=compact(art.metrics(b)[slot]),
            past=past,
            fits=_FITS.get(slot, ""),
        )
        raw = desk.ask("best_practice", prompt, schema, 900, picture) or {}
        one, two = raw.get("score_a"), raw.get("score_b")
        if not isinstance(one, int) or not isinstance(two, int):
            return {"adopt": False, "score_now": 0, "score_candidate": 0, "notes": notes}
        votes.append((one, two) if a is current else (two, one))
        notes = [str(n) for n in raw.get("notes", []) if str(n).strip()][:4]
        if votes[-1][1] <= votes[-1][0]:
            break  # it has to win both: no need to ask again
    now, new = (round(sum(v[i] for v in votes) / len(votes), 1) for i in (0, 1))
    return {
        "adopt": all(new > now for now, new in votes) and len(votes) == 2,
        "score_now": now,
        "score_candidate": new,
        "notes": notes,
    }
