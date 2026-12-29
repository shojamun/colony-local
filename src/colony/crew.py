"""A crew: helpers brought in for one assignment that is more than one of them can do.

    split    the team's lead cuts the assignment into pieces, or leaves it whole
    work     one helper per piece, AT_ONCE at a time. A helper knows its own piece and what all
             pieces share, and reports to the lead
    again    what a helper couldn't do goes to a fresh one, once, with the reason
    review   the lead looks at all of it side by side, and may have pieces that don't fit redone
    report   the front desk hears from the lead only

A piece that is finished is kept, so a second attempt at the request does only the rest.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from colony.coding import without_code
from colony.studio.desk import Desk, form, listed, text, whole

MOST = 12  # pieces in one assignment
REDONE = 2  # pieces the lead may have done again
# Two model calls at once do the same work in 2/3 of the time, and three are no better. Four take
# half, but then the code team's larger model no longer fits on the card (docs/TEAMS.md).
AT_ONCE = 2


@dataclass(frozen=True)
class Handed:
    """What a helper hands to its lead, and a team to the front desk."""

    ok: bool
    said: str
    files: tuple[Path, ...] = ()


@dataclass(frozen=True)
class Crew:
    """How a team grows for a large assignment."""

    lead: str  # the agent who splits the work and looks at the result
    piece: str  # what one helper makes
    sheet: Callable[[list[list[Path]]], bytes] | None = None  # the pieces' files as one picture


SEEN = 1200  # characters of each text that the lead looks at

# Nothing reads "gets": it is there to think first. With it 60 of 69 splits were right, without 51.
_SPLIT = """You lead the {team} team. This came in:
{want}

You can bring in helpers. One helper makes {piece}. Helpers work at the same time and can't see
each other's work. Plan who makes what, only for your team's part of it:
- gets: what they will have in hand at the end, in a few words, such as "one letter", "a table of
  four rows", "six pictures"
- number: how many they ask for, if they name or list them. 0 if they want several without saying
  how many: then choose 3 to 6
- apart: true if every piece can be made without seeing another. False if one sums up, compares,
  rewrites or continues another: then one helper does it all
- pieces: one for each helper, at most {most}, so that together they are what was asked for:
  nothing missing, nothing extra. One thing with several parts or details is one piece, and so is
  one list of ideas. For each a title of a few words, and the task: all its helper has to know, as
  they see nothing else. What it is, and the sizes, colours and numbers it was given. No two
  tasks are the same, but add no colours or details of your own where theirs already differ
- shared: what they asked all pieces to have in common, in their words, or "". Don't make up a
  style they didn't ask for"""

_REVIEW = """You lead the {team} team. This came in:
{want}

Your helpers handed in these pieces:
{pieces}
{shown}
Look at them as one set. Name a piece only if whoever asked would send it back: it is the wrong
thing, or clearly doesn't belong with the others. Good enough is enough.
- sees: what you see, in a sentence or two
- fine: true if the set can go out as it is, which is usual
- again: if it isn't fine, the numbers of the pieces to do again, each with what must change"""


def together(
    desk: Desk,
    team: str,
    crew: Crew,
    work: Callable[[str, Path], Handed],
    want: str,
    folder: Path,
    kept: dict[str, Any],
    save: Callable[[], None],
) -> Handed:
    """The assignment, by as many helpers as it takes. `kept` is where the state of the work goes,
    and `save` is called whenever it changed."""
    if not kept:
        kept |= split(desk, team, crew, want)
        save()
    pieces: list[dict[str, Any]] = kept["pieces"]
    if len(pieces) < 2:
        return work(want, folder)  # in the words it came in

    def run(n: int, again: str) -> Handed:
        p = pieces[n]
        told = p["piece"] + (f"\n\nAll pieces of the set: {kept['shared']}" * bool(kept["shared"]))
        told += f"\n\nAn earlier try was sent back: {again}" if again else ""
        desk.log.emit("crew.started", agent=crew.lead, team=team, helper=n + 1, piece=p["title"])
        # every try has its own folder, as a crashed one may have left files
        return work(told, folder / f"{n + 1}-{p['tries']}")

    def everyone(todo: dict[int, str]) -> None:
        """Each piece, with why it is done again. Helpers only hand in: this thread alone keeps
        the state. A crash is raised once all are back."""
        crash: Exception | None = None
        for n in todo:
            pieces[n]["tries"] = pieces[n].get("tries", 0) + 1
        with ThreadPoolExecutor(AT_ONCE, thread_name_prefix=team) as helpers:
            running = {helpers.submit(run, n, why): n for n, why in todo.items()}
            for back in as_completed(running):
                n = running[back]
                p = pieces[n]
                try:
                    got = back.result()
                except Exception as e:
                    if not p.get("crashed"):
                        p["crashed"], crash = True, e
                        save()
                        continue
                    # twice: it is this piece, and the others mustn't suffer for it
                    got = Handed(False, f"It crashed: {e!r}"[:200])
                if got.ok or not p.get("ok"):  # a failed redo doesn't replace what was fine
                    files = [f.relative_to(folder).as_posix() for f in got.files]
                    p |= {"ok": got.ok, "said": got.said, "files": files}
                save()
                desk.log.emit("crew.finished", agent=crew.lead, team=team, helper=n + 1, ok=got.ok)
        if crash:
            raise crash

    everyone({n: "" for n, p in enumerate(pieces) if "ok" not in p})
    if not kept.get("reviewed"):
        failed = {n: str(p["said"])[:300] for n, p in enumerate(pieces) if not p["ok"]}
        everyone(failed)
        wrong = review(desk, team, crew, want, pieces, folder)
        everyone(wrong)
        kept["reviewed"] = True
        save()
    return report(kept, folder)


def split(desk: Desk, team: str, crew: Crew, want: str) -> dict[str, Any]:
    piece = form({"title": text(60), "task": text(400)})
    fields = {
        "gets": text(80),
        "number": whole(0, 999),
        "apart": {"type": "boolean"},
        "pieces": listed(piece, 1, MOST),
        "shared": text(300),
    }
    prompt = _SPLIT.format(team=team, want=want, piece=crew.piece, most=MOST)
    # without the code tool: the offer of it made leads split a story from its own summary
    plain = replace(desk, client=without_code(desk.client))
    said = plain.ask(crew.lead, prompt, form(fields), 3000)
    if said is None or not said["apart"]:
        return {"asked": 1, "pieces": [], "shared": ""}  # one does it all, in the right order
    every = {(p["title"].strip(), p["task"].strip()): p for p in said["pieces"]}
    pieces = [{"title": title or task, "piece": f"{title}. {task}"} for title, task in every]
    titles = [p["title"] for p in pieces]
    desk.log.emit("crew.split", agent=crew.lead, team=team, asked=said["number"], pieces=titles)
    return {"asked": said["number"], "pieces": pieces, "shared": said["shared"].strip()}


def _start(said: str) -> str:
    """Marked if it isn't all: a lead had whole texts redone as "cut off"."""
    return said if len(said) <= SEEN else f"{said[:SEEN]} [the rest is there, but not shown]"


def review(
    desk: Desk, team: str, crew: Crew, want: str, pieces: list[dict[str, Any]], folder: Path
) -> dict[int, str]:
    """What the lead wants done again, and why."""
    done = [n for n, p in enumerate(pieces) if p["ok"]]
    if len(done) < 2:
        return {}
    picture = None
    if crew.sheet:
        picture = crew.sheet([[folder / f for f in pieces[n]["files"]] for n in done])
    # numbered as on the picture, which has no gaps
    lines = [
        f"{i}. {pieces[n]['piece']}" + ("" if picture else f"\n{_start(str(pieces[n]['said']))}")
        for i, n in enumerate(done, 1)
    ]
    # With a piece missing, a lead that saw the request had good ones redone for it, 8 times of 8.
    # Telling it that the piece is missing didn't help. The answer says so anyway.
    prompt = _REVIEW.format(
        team=team,
        want=want if len(done) == len(pieces) else "Several pieces, for one set.",
        pieces="\n".join(lines),
        shown="The picture shows them, numbered.\n" if picture else "",
    )
    again = form({"number": whole(1, len(done)), "change": text(200)})
    fields = form(
        {"sees": text(300), "fine": {"type": "boolean"}, "again": listed(again, 0, REDONE)}
    )
    said = desk.ask(crew.lead, prompt, fields, 700, picture)
    if said is None or said["fine"]:
        return {}
    wrong = {done[a["number"] - 1]: a["change"] for a in said["again"]}
    desk.log.emit("crew.reviewed", agent=crew.lead, team=team, again=list(wrong.values()))
    return wrong


def report(kept: dict[str, Any], folder: Path) -> Handed:
    """One answer from all pieces, which says what isn't there."""
    pieces = kept["pieces"]
    done = [p for p in pieces if p["ok"]]
    out = [f"## {p['title']}\n{p['said']}" for p in done]
    missing = [f"- {p['title']}: {p['said']}" for p in pieces if not p["ok"]]
    if missing:
        out.append("Not done:\n" + "\n".join(missing))
    if kept["asked"] > len(pieces) == MOST:
        out.append(f"That is {len(pieces)} of the {kept['asked']} asked for. Ask for the rest.")
    files = tuple(folder / f for p in done for f in p["files"])
    return Handed(bool(done), "\n\n".join(out), files)


def progress(kept: dict[str, Any]) -> str:
    """How far a crew is, for the dashboard. Empty when one does it all."""
    pieces = kept.get("pieces", [])
    if len(pieces) < 2:
        return ""
    done = sum("ok" in p for p in pieces)
    helpers = min(AT_ONCE, len(pieces) - done) or 1
    return f"{done} of {len(pieces)} pieces, {helpers} helper{'s' * (helpers > 1)} on it"
