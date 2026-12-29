"""Changes to Colony that someone asks for in the chat.

They become a plan on the board, already accepted, and Colony's `builder` takes it from there: it
writes the change when nothing else is going on, GitHub tests it, and the user merges it. Whoever
asks gets told which of that will happen, as nothing has been built when the answer comes.
"""

from __future__ import annotations

import ast
import hashlib
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from colony import page, playtest, proposals
from colony.chats import NOW
from colony.crew import Handed
from colony.proposals import Design, Signal
from colony.store import Store
from colony.studio.desk import Desk, fitting, form, listed, text
from colony.surgery import KEPT, Piece, pieces, source

PLANS = 3  # until the critic finds nothing
ROOM = (7000, 4500, 2500)  # characters of code: a model reads 8192 tokens, with its answer
MOST_PLACES = 2  # the builder changes no more
READ = 8  # functions read before planning
FILES = 5  # that it looks into
HITS = 25  # that the search adds
OTHER = "none of these"
_WHERE = """Someone who uses Colony asks for a change to it:
{want}

Colony is an app in which AI agents do work for people. Its dashboard has a floor: pixel-art rooms
on a canvas, where the agents walk around, and so do whoever uses it ("me") and a cat. These of its
files can be changed:
{files}

What is on the floor, by its name in the code, and what a click on it does:
{things}

- title: the change, in at most eight words
- means: what they mean, in one sentence: which of these things on the floor, if it is one, and what
  it does now that should be different. Go by what a visitor of the floor sees, not by file names
- files: where to look for what has to change, two to {most}, the most promising first. What the
  floor looks like while it runs, what hangs, moves and reacts there, and its cards, is drawn by
  play.js and world.js
- words: 6 to 12 single words to search all the code for: each thing they mention, other names a
  programmer may have given it, and what it does or what happens to it"""

_READ = """Someone who uses Colony, an app in which AI agents do work, asks for a change to it:
{want}

The files where it may have to be made, with their functions:
{outline}

A search of all the code for {words} found these, best first, with lines that match:
{found}

Which functions would you read before you plan it? Those that already deal with the thing they
mean, wherever that is; one that does something like it for something else, as an example to go by;
and if it should happen by itself, what runs all the time. Two to {most}, the most promising first.
"{other}" if there are none."""

_HOW = """Someone who uses Colony, an app in which AI agents do work, asks for a change to it:
{want}

The functions that may have to do with it:
{code}

{faults}Plan the smallest change that gives them what they asked for, for a programmer who may
change two functions at most. Go by the code above: what does it do now with the thing they mean?
- work: think first. What do they take for granted that this code doesn't do yet? The plan has to
  bring that too. Which of this code runs when, and does something here already do a thing like
  it, to go by? What starts it, what carries it on, what ends it, and what must be remembered
  from one frame to the next?
- change: what is different afterwards, step by step, with the state it keeps, the conditions and
  the functions it calls, so that nobody has to guess
- functions: the one whose own code is different then, and a second only if the first can't do it
  alone. Only what is in them can change: no new files, settings, or fields that other code sends
- alternative: another way to do it, and why it is worse
- risk: what could break
- size: small, medium or large
- seen: what they will see when it works, in one sentence"""


_CHECK = """Someone who uses Colony, an app in which AI agents do work, asked for this:
{want}

The functions that may have to do with it:
{code}

The plan, for a programmer who may change two functions and add helpers and lines of state:
{plan}

Go through it as if it were built and running, from the moment it starts until they see it.
- walk: what happens, step by step, by the code above. What starts it, and does that code run when
  it has to? Does each thing that the plan uses exist, and do what the plan thinks it does? What
  that they asked for is not there in the end?
- faults: each thing that is wrong or missing, with what to do instead. An empty list if it works.
  Not style, and nothing that they didn't ask for
- more: functions not shown above that a better plan needs to know, by the names on the form"""

_FAULTS = """An earlier plan was sent back: {plan}
What was wrong with it:
{faults}

"""


def files(src: Path) -> dict[str, str]:
    """What the builder may change, each with the first sentence about it."""
    out = {}
    for path in sorted(src.rglob("*.py")):
        doc = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8")))
        if doc and path.name not in KEPT:
            out[path.name] = re.split(r"\.\s|\n\n", doc)[0].replace("\n", " ")[:140]
    for name in page.FLOOR:
        if (script := src / page.STATIC / name).is_file():
            names = [n for n, _, _ in page.functions(script.read_text(encoding="utf-8"))]
            out[name] = f"{page.about(script)}. Its functions: {', '.join(names)}"
    return out


def things(src: Path) -> str:
    """What stands on the floor. "Art" is what the code calls its drawings, and the art on the
    walls is a "frame": without this list the planner went to the drawings."""
    script = src / page.STATIC / "play.js"
    said = script.read_text(encoding="utf-8") if script.is_file() else ""
    found = re.findall(r'(\w+):\["([^"]+)", "([^"]+)"', said)
    return "\n".join(f"- {name}: {label}, {does}" for name, label, does in found)


def _functions(src: Path, chosen: list[str], names: list[str]) -> str:
    """Every function on the list, and what is said about its file and the page's functions."""
    said = [f"{f}: {files(src)[f][:140]}" for f in chosen if f not in page.FLOOR]
    said += [page.outline(src / page.STATIC / f) for f in chosen if f in page.FLOOR]
    return "\n".join([*said, "", *names])[:16000]


def without_plans(want: str) -> str:
    """What they said, and nothing that Colony had answered. Told "I meant the pictures in the
    frames", the planner copied the plan that had been wrong. Later it took the same plan from
    the summary of the conversation: of 7 plans with that none worked, and without it about half."""
    before, end, now = want.rpartition(NOW)
    if not end:
        return want
    said = re.findall(r"^They asked: (.*?)(?=\n+They (?:got|asked):|\Z)", before, re.M | re.S)
    earlier = "\n".join(f"- {x.strip()}" for x in dict.fromkeys(said) if x.strip() != now.strip())
    if not earlier:
        return now.strip()
    return (
        f"{now.strip()}\n\nWhat they had asked for before, only to know what they mean:\n{earlier}"
    )


@dataclass(frozen=True)
class Planned:
    title: str
    means: str
    changes: list[Piece]
    design: Design
    seen: str


def search(src: Path, words: list[str]) -> list[tuple[Piece, list[str]]]:
    """The functions with most of these words, each with lines that have them. A word that few
    functions have counts for more, and one in the function's name for most."""
    words = list(dict.fromkeys(w for x in words for w in re.findall(r"[a-z]{3,}", x.lower())))
    names = sorted({f.name for f in src.rglob("*.py")} - KEPT) + list(page.FLOOR)
    code = {p: source(src, p) for p in pieces(src, names)}
    low = {p: text.lower() for p, text in code.items()}
    worth = {}
    for w in words:
        having = sum(w in text for text in low.values())
        worth[w] = math.log(len(low) / having) if having else 0.0

    def score(p: Piece) -> float:
        name = p.name.lower()
        return sum(worth[w] * (3 if w in name else 1) for w in words if w in low[p])

    best = sorted((p for p in low if score(p) > 0), key=lambda p: -score(p))[:HITS]
    rare = sorted(words, key=lambda w: -worth[w])
    return [(p, _matching(code[p], rare)) for p in best]


def _matching(text: str, words: list[str]) -> list[str]:
    lines = [x.strip() for x in text.split("\n")]
    hits = [next((x for x in lines[1:] if w in x.lower()), "") for w in words]
    return [lines[0][:140], *(x[:140] for x in list(dict.fromkeys(h for h in hits if h))[:2])]


def _shown(src: Path, read: list[Piece], room: int) -> str:
    """Their code, and for the page also when it runs and what else there is to call."""
    code = ""
    for p in read:  # the first are the most promising, and there is room for so much
        if len(code) + len(its := source(src, p)[:3500]) < room:
            code += f"### {p}\n{its}\n\n"
    if not (floor := [p for p in read if p.is_page]):
        return code
    static = src / page.STATIC
    runs = "\n".join(page.callers(static / "play.js", p.name, 2) for p in floor)
    offers = "\n".join(page.outline(static / f) for f in page.FLOOR)
    return f"{code}When they run:\n{runs}\n\n{playtest.shapes(src)}\n\nWhat the page has:\n{offers}"


def _places(change: str, known: list[str]) -> list[str]:
    """The functions that the steps of a plan are in. 11 of 23 plans said "In `think`, ..." and
    listed others. `known` is every function there is, not only those read: `think` often wasn't."""
    names = dict.fromkeys(re.findall(r"\b[Ii]n `(\w+)(?:\([^`]*\))?`", change))
    named = [f for n in names for f in known if f.endswith(f": {n}")]
    return named if 0 < len(named) <= MOST_PLACES else []


def _planned(
    desk: Desk,
    want: str,
    code: Callable[[int], str],
    read: list[str],
    faults: str,
    known: list[str],
) -> tuple[Design, list[str], str] | str:
    fields = form(
        {
            "work": text(1500),
            "change": text(1400) | {"minLength": 40},
            "functions": listed({"type": "string", "enum": read}, 1, 2),
            "alternative": text(500) | {"minLength": 15},
            "risk": text(300) | {"minLength": 10},
            "size": {"type": "string", "enum": ["small", "medium", "large"]},
            "seen": text(200),
        }
    )

    def prompt(room: int) -> str:
        return _HOW.format(want=want, code=code(room), faults=faults)

    how = fitting(desk, "front_desk", prompt, fields, 1800, ROOM)
    if how is None:
        return "The plan was cut off."
    del how["work"]
    seen, given = how.pop("seen"), list(dict.fromkeys(how.pop("functions")))
    changes = _places(how["change"], known) or given
    try:
        design = Design(**how)
    except ValidationError as e:
        return f"The plan was no use: {e.errors()[0]['msg']}."
    told = f"In {' and '.join(changes)}: {design.change.strip()}"
    return design.model_copy(update={"change": told}), changes, seen


def plan(desk: Desk, src: Path, want: str) -> Planned | str:
    """What to change and where, or why there is no plan. It searches, reads, and then plans."""
    want = without_plans(want)
    known = files(src)
    listing = "\n".join(f"- {n}: {d}" for n, d in known.items())
    fields = form(
        {
            "title": text(80),
            "means": text(300),
            "files": listed({"type": "string", "enum": list(known)}, 1, FILES),
            "words": listed(text(24) | {"minLength": 3}, 4, 12),
        }
    )
    where = desk.ask(
        "front_desk",
        _WHERE.format(want=want, files=listing, things=things(src), most=FILES),
        fields,
        500,
    )
    if where is None:
        return "The plan was cut off."
    chosen = list(dict.fromkeys(where["files"]))
    found = search(src, where["words"])
    inside = {str(p): p for p in pieces(src, chosen)}
    there = inside | {str(p): p for p, _ in found}
    if any(p.is_page for p in there.values()):
        there |= {str(p): p for p in pieces(src, list(page.FLOOR))}
    prompt = _READ.format(
        want=want,
        outline=_functions(src, chosen, list(inside)),
        words=", ".join(where["words"]),
        found="\n".join(f"- {p}\n" + "\n".join(f"    {x}" for x in xs) for p, xs in found),
        most=READ,
        other=OTHER,
    )
    some = {"type": "string", "enum": [*there, OTHER]}
    look = desk.ask("front_desk", prompt, form({"functions": listed(some, 1, READ)}), 500)
    if look is None:
        return "The plan was cut off."
    read = [f for f in dict.fromkeys(look["functions"]) if f in there]
    if not read:
        return "It needs a part of Colony that isn't there yet, or that it may not change itself."

    def code(room: int) -> str:
        return _shown(src, [there[f] for f in read], room)

    def check(room: int) -> str:
        return _CHECK.format(want=want, code=code(room), plan=design.change)

    open_ = [f for f, p in there.items() if p.name not in page.HELPERS]
    faults, best = "", None
    for _ in range(PLANS):
        mine = [f for f in read if f in open_] or open_
        got = _planned(desk, want, code, mine, faults, open_)
        if isinstance(got, str):
            if best is None:
                return got
            break  # the last one is better than none
        design, changes, seen = best = got
        if wrong := page.misplanned(design.change):
            faults = _FAULTS.format(plan=design.change, faults="\n".join(wrong))
            continue
        some = {"type": "string", "enum": [f for f in there if f not in read] or [OTHER]}
        fields = {"walk": text(1500), "faults": listed(text(300), 0, 4), "more": listed(some, 0, 3)}
        said = fitting(desk, "quality", check, form(fields), 1300, ROOM)
        if said is None or not said["faults"]:
            break
        faults = _FAULTS.format(plan=design.change, faults="\n".join(said["faults"]))
        read += [f for f in said["more"] if f in there]
    title = where["title"].strip().rstrip(".") or "A change someone asked for"
    return Planned(title, where["means"], [there[f] for f in changes], design, seen)


def take(desk: Desk, store: Store, src: Path, want: str) -> Handed:
    """Plan it, and put it on the board for the builder."""
    got = plan(desk, src, want)
    if isinstance(got, str):
        return Handed(False, got)
    # the same request again is the same plan
    key = f"asked-{hashlib.sha256(want.encode()).hexdigest()[:10]}"
    modules = list(dict.fromkeys(p.path.rsplit("/", 1)[-1] for p in got.changes))
    said = f"Asked for by the user: {got.means}"
    signal = Signal(key, got.title, said, [], got.seen, 10.0, modules)
    proposals.wish(store, desk.log, signal, got.design, without_plans(want))
    next_ = (
        "Nothing is built yet. Colony's builder tries it by itself as soon as nothing else is "
        "going on. If the tests pass, a pull request waits for you, and nothing changes before "
        "you merge it."
    )
    return Handed(True, f"**{got.title}** is on the Plans page.\n\n{got.design.change}\n\n{next_}")
