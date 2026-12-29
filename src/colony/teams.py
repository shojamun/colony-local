"""The teams the front desk can send work to, and how each takes an assignment in words."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from colony import asked
from colony.coach import Advice, advice_from
from colony.codeteam import CodeTeam
from colony.crew import Crew, Handed
from colony.experts import consult
from colony.frontdesk import OURS, SELF, Team
from colony.research import ABOUT, approved, as_text, investigate
from colony.store import Store
from colony.studio import pictures, pixels
from colony.studio.desk import Desk, form, text, whole
from colony.studio.library import Library, as_found
from colony.studio.orders import LARGEST, deliver
from colony.studio.pixels import PAINTS
from colony.studio.team import Order
from colony.web import Reader

_ORDER = """Fill in the order form for a pixel artist, from this assignment:
{want}

- task: what to make and what matters about it
- name: what people must recognise it as, in a few words
- kind: tile if it repeats in every direction, such as a floor or a wall, otherwise object
- width and height: in pixels, 8 to {most}. 32 by 32 if nothing is said
- colour: the colour all of it should have, if the assignment names one. Otherwise any, also when
  only a part has a colour, such as a house with a red roof
- look: the style it should have. "Clean, readable pixel art." if nothing is said"""


def art(desk: Desk, library: Library, want: str, folder: Path) -> Handed:
    fields = {
        "task": text(500),
        "name": text(60),
        "kind": {"type": "string", "enum": ["object", "tile"]},
        "width": whole(8, LARGEST),
        "height": whole(8, LARGEST),
        "colour": {"type": "string", "enum": ["any", *PAINTS]},
        "look": text(200),
    }
    said = desk.ask("art_director", _ORDER.format(want=want, most=LARGEST), form(fields), 700)
    if said is None:
        return Handed(False, "The order form was cut off.")
    colour = said["colour"] if said["colour"] in PAINTS else ""
    size = (said["width"], said["height"])
    order = Order(said["task"], said["name"], said["kind"], *size, colour=colour)
    look = replace(desk, about=f"The look this project wants: {said['look']}")
    ok, report = deliver(look, order, library, folder)
    if not ok:
        return Handed(False, report)
    what = f"A pixel-art {order.kind}, {order.width}x{order.height}: {order.name}."
    what += f" {report.splitlines()[-1]}"
    return Handed(True, what, tuple(sorted(folder.glob("*.png"))))


def side_by_side(pieces: list[list[Path]]) -> bytes:
    small = [next(f for f in files if not f.stem.endswith("-large")) for files in pieces]
    sprites = [as_found(pixels.read_png(f.read_bytes())) for f in small]
    return pictures.sheet({}, sprites, tiled=False)


_WRITE = """Do this:
{want}

Reply with the finished text and nothing else. Use what you know well, and what you are told
here. You can't look anything up: if it depends on a fact you aren't sure of, say so in the text
instead of guessing."""


def write(desk: Desk, want: str) -> Handed:
    # not as the front desk, which welcomed people in the middle of a text about bakers
    desk = replace(desk, about="You write texts for whoever asks.")
    said = desk.ask("reporter", _WRITE.format(want=want), form({"text": text(6000)}), 2500)
    if said is None or not said["text"].strip():
        return Handed(False, "The text was cut off: ask for something shorter.")
    return Handed(True, said["text"].strip())


_REPLY = """You are the front desk of Colony, a company of AI teams on this person's own PC. The
teams: research reads public web pages, writing writes texts, experts work out hard questions, art
draws small pixel art, code writes small Python modules. Colony itself can be changed too: ask for
it, and it is planned for Colony's own builder. Nobody here can send, buy or book anything.

{want}

Answer them yourself, briefly and friendly, as in a chat. Go by what was said before, if anything
was, and by the list of teams. If they want something that isn't there, say so. Nobody is working
on anything, so don't say so and don't promise it. If they only thank you or tell you something,
answer just that, in a sentence."""


def reply(desk: Desk, want: str) -> Handed:
    said = desk.ask("front_desk", _REPLY.format(want=want), form({"text": text(2000)}), 800)
    if said is None or not said["text"].strip():
        return Handed(False, "The answer was cut off.")
    return Handed(True, said["text"].strip())


def think(desk: Desk, want: str) -> Handed:
    got = consult(desk, want)
    return Handed(True, got.said) if got else Handed(False, "No expert got to an answer.")


def research(desk: Desk, reader: Reader, want: str) -> Handed:
    got = investigate(replace(desk, about=ABOUT), reader, want)
    return Handed(bool(got.points), as_text(got))


def everyone(
    desk: Desk, other: str, store: Store, home: Path, advice: Advice | None = None
) -> dict[str, Team]:
    """`advice`: the coach's for each team, by default what is in use."""
    advice = advice or advice_from(store)

    def told(team: str) -> Desk:
        return replace(desk, advice=advice(team))

    library = Library(home / "art-library", desk.log)

    def look_up(want: str, _: Path) -> Handed:
        # the sites are read each time: the user may have approved one since
        reader = Reader(home / "web", desk.log, allowed=approved(store))
        return research(told("research"), reader, want)

    def build(want: str, folder: Path) -> Handed:
        b = CodeTeam(told("code"), other, store, home / "workspaces").build(want, folder)
        return Handed(b.ok, b.said, b.files)

    return {
        "research": Team(
            "answers a question from public web pages, with quotes and sources: facts, "
            "comparisons, how things work. It reads a short list of sites such as Wikipedia, "
            "Python's documentation and GitHub, and can't search the web, log in or see prices "
            "in shops",
            look_up,
            Crew("squad_lead", "one search: a question about one subject, or a few about the same"),
        ),
        "writing": Team(
            "writes text, and answers what needs no looking up: letters, posts, stories, plans, "
            "ideas, summaries of what it is given, everyday questions. It only writes: it can't "
            "send or publish anything. Facts that must be right are research",
            lambda want, _: write(told("writing"), want),
            Crew("squad_lead", "one text of up to 1200 words, or one chapter of a longer one"),
        ),
        "experts": Team(
            "work out the answer to a question that takes thinking or special knowledge: math, "
            "physics, chemistry, biology, health and symptoms, law and rights, logic. They "
            "explain it, and look nothing up. What is written about a subject is research",
            lambda want, _: think(told("experts"), want),
            Crew("squad_lead", "one question, with everything that belongs to it"),
        ),
        "art": Team(
            f"makes one small piece of pixel art, up to {LARGEST}x{LARGEST} pixels: an object or "
            "a repeating tile. No photos, large pictures, logos with words, or animation. One "
            "step for each piece",
            lambda want, folder: art(told("art"), library, want, folder),
            Crew("art_director", "one picture of one thing, or one tile", side_by_side),
        ),
        "code": Team(
            "writes one small, tested Python module: a converter, calculator, checker, "
            '"something that turns A into B", anything that works things out again and again. No '
            "files, web, windows, web pages or whole programs",
            build,
        ),
        OURS: Team(
            # any shorter, and other requests went astray: see evals/route.toml
            "plans a change to Colony itself, the app this chat is part of: its floor with the "
            "agents, furniture and pictures in the lobby, workshop, library, garden, gallery and "
            "other rooms, its dashboard, or how its agents work. Colony's own builder makes it "
            "later. Not for things that are used outside Colony",
            lambda want, _: asked.take(told(OURS), store, Path(__file__).parent, want),
        ),
        # last: named first, it made "something that turns 90 minutes into 1h 30m" nobody's work
        SELF: Team(
            "small talk, thanks, questions about what was said in this conversation, and about "
            "what the teams can do",
            lambda want, _: reply(desk, want),
        ),
    }
