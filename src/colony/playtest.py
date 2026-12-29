"""The floor, run without a browser: does it still work with a change in it, and what is different?

`node --check` sees that a script is well formed, not that it asks for something there isn't. A
change to the floor was once approved that would have stopped it with the first swap of a picture.
So the scripts run for some minutes of floor time in a node process that has no files, no network
and no other programs, only what comes in through stdin (`playtest.js`).
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

from colony.page import FLOOR, HOW_IT_WORKS, STATIC
from colony.policy import check_command, locked
from colony.sandbox import ENV_KEEP
from colony.schemas import Role

MINUTES = 10  # of floor time, a few seconds here
LIMIT_S = 150.0
RUNNER = Path(__file__).with_name("playtest.js")


@dataclass(frozen=True)
class Played:
    errors: list[str]
    pictures: list[int]  # how many frames got another picture, for each moment when any did
    stops: dict[str, int]  # beside what the agents came to a stand
    fields: dict[str, int]  # what about the things changed, as in "lamp.off"
    poses: dict[str, int]
    did: dict[str, int] = field(default_factory=dict)  # what changed with an agent standing there
    how: dict[str, list[str]] = field(default_factory=dict)  # by what: a field, or a colour
    unset: dict[str, list[str]] = field(
        default_factory=dict
    )  # read, but never set. Where: if traced
    ran: dict[str, int] = field(default_factory=dict)  # "world.js:12": how often, of new lines
    steps: int = 0
    alone: int = 0  # pictures that changed while no agent was at any frame
    framed: int = 0  # frames with a picture, at the end
    places: int = 0  # frames whose picture ever changed
    agents: int = 0
    shapes: list[str] = field(default_factory=list)
    props: list[str] = field(default_factory=list)  # the kinds of things on the floor
    examples: dict[str, str] = field(default_factory=dict)  # of an agent beside a thing


def available() -> bool:
    """Whether node is here and can be locked in: older ones can't be kept off the network."""
    return _locks(shutil.which("node"))


@cache
def _locks(node: str | None) -> bool:
    if node is None:
        return False
    said = subprocess.run([node, "--help"], capture_output=True, text=True, check=False).stdout
    return "--permission" in said and "--allow-net" in said


def _page(src: Path) -> list[tuple[str, str]]:
    static = src / STATIC
    html = (static / "index.html").read_text(encoding="utf-8")
    inline = re.findall(r"<script>\n(.*?)</script>", html, re.DOTALL)
    names = sorted(FLOOR, reverse=True)  # world.js comes first, as on the page
    scripts = [(f, (static / f).read_text(encoding="utf-8")) for f in names]
    return scripts + [("index.js", x) for x in inline[-1:]]


def can(src: Path) -> bool:
    return (src / STATIC / "index.html").is_file() and available()


def play(src: Path, minutes: int = MINUTES) -> Played:
    """Runs the floor of the code in `src` with the default art and nobody at work."""
    return _play(tuple(_page(src)), minutes)


@lru_cache(maxsize=8)
def _play(
    scripts: tuple[tuple[str, str], ...],
    minutes: int,
    added: tuple[tuple[str, tuple[int, ...]], ...] = (),
    trace: tuple[str, ...] = (),
) -> Played:

    from colony.api import ArtState
    from colony.dashboard import scene as dash

    node = shutil.which("node") or "node"
    argv = [node, *locked(RUNNER)]
    check_command(Role.EFFICIENCY, argv)
    looks = ArtState(Path(tempfile.gettempdir()) / "colony-no-art").payload()
    asked: dict[str, Any] = {
        "scripts": scripts,
        "assets": {**dash.assets(), **looks},
        "scene": {**dash.scene([], time.time()), "art_version": looks["art_version"]},
        "minutes": minutes,
        "added": dict(added),
        "trace": trace,
    }
    try:
        done = subprocess.run(
            argv,
            input=json.dumps(asked, default=str).encode(),
            cwd=tempfile.gettempdir(),
            env={k: os.environ[k] for k in ENV_KEEP if k in os.environ},
            capture_output=True,
            timeout=LIMIT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return Played([f"the floor hangs: no end after {LIMIT_S:.0f} s"], [], {}, {}, {})
    try:
        return Played(**json.loads(done.stdout))
    except (ValueError, TypeError):
        said = done.stderr.decode(errors="replace").strip()[-300:]
        return Played([f"the floor didn't start: {said}"], [], {}, {}, {})


PICTURES, STOPS = SHOWS = (  # what a visitor would see, so what a plan can promise
    "other pictures are shown in the frames",
    "agents walk to things and do something there",
)
POSES, THINGS = (
    "agents take poses that they didn't take before",
    "something about the things changes by itself",
)


_UNDECLARED = re.compile(
    r"not (?:\w+ )?defined|undefined (?:in|variable)|is undefined\b|Refer"
    r"enceError|undeclared",
    re.I,
)


def _drawn(src: Path) -> set[str]:
    code = "".join(text for _, text in _page(src))
    return set(re.findall(r"""\bpose === ["'](\w+)["']""", code))


def unset(src: Path, base: Path) -> str:
    """What the code in `src` reads that nothing sets, unlike the code in `base`. A draft asked an
    agent for its `w.x`, got undefined, and so no agent was ever near a frame, without an error."""

    def sets(name: str, folder: Path) -> int:
        code = "".join(text for _, text in _page(folder))
        return len(re.findall(rf"\.{re.escape(name)}\s*(?:[-+*/|&?]*=(?!=)|\+\+|--)", code))

    # use(x) asks a thing whether it is a cat: old code may, two good drafts only called it
    now, was = dict(_page(src)), {x.strip() for _, t in _page(base) for x in t.split("\n")}

    def old(place: str) -> bool:
        name, _, line = place.partition(":")
        return name in now and now[name].split("\n")[int(line) - 1].strip() in was

    if new := [x for x in play(src).unset if x not in play(base).unset]:
        where = _play(tuple(now.items()), 2, trace=tuple(new)).unset
        new = [x for x in new if not where.get(x) or not all(map(old, where[x]))]
    # what a click sets isn't set here, where nobody clicks
    new = [x for x in new if sets(n := x.split(".")[1], src) <= sets(n, base)]
    if new:
        return (
            f"it reads what isn't there, and gets undefined: {', '.join(new)}. Nothing sets that. "
            "Where an agent is: cellOf(w), as [x, y]. What else there is was shown to you"
        )
    # an agent that "reaches" for a picture just stood there: no code draws that
    drawn = _drawn(src)
    poses = {x.removeprefix("pose ") for x in play(src).poses.keys() - play(base).poses.keys()}
    if lists := [x for x in poses if "," in x]:
        return f"a pose is one word, and this is a list: {lists[0]}. Take one of them with pick()"
    if still := sorted(poses - drawn - {"idle"}):
        return (
            f"nothing draws the pose {', '.join(still)}, so the agent only stands there. These "
            f"are drawn: {', '.join(sorted(drawn))}"
        )
    return ""


def never(src: Path, base: Path) -> str:
    """Which of the new conditions never held, and what was never called. One function waited for
    the pose "interacting" and nothing ever set it; told only that no picture had changed, the
    coder wrote the same again. And how often a chance was taken: a good draft was refused for
    `Math.random() < 0.001`, on a line that isn't reached every frame."""
    now, was = _page(src), dict(_page(base))
    added = []
    for name, code in now:
        match = difflib.SequenceMatcher(
            None, was.get(name, "").split("\n"), code.split("\n"), False
        )
        new = [n + 1 for t, _, _, a, b in match.get_opcodes() if t != "equal" for n in range(a, b)]
        added.append((name, tuple(new)))
    ran = _play(tuple(now), MINUTES, tuple(added)).ran
    out, chances = [], []
    for name, code in now:
        lines = code.split("\n")
        chances += [
            f"- came by {times} times in ten minutes, all agents together: {lines[n - 1].strip()}"
            for where, times in ran.items()
            for n in [int(where.split(":")[1])]
            if times and where.startswith(f"{name}:") and "Math.random()" in lines[n - 1]
        ]
        for n in range(len(lines), 0, -1):
            if ran.get(f"{name}:{n}", 1):
                continue
            above = n - 1
            while above > 1 and re.match(r"\s*(//.*)?$", lines[above - 1]):
                above -= 1
            head = lines[above - 1].strip()
            if ran.get(f"{name}:{above}", 1) and head.rstrip("/ ").endswith("{"):
                what = "never called" if head.startswith("function") else "never true"
                out.append(f"- {what}: {head[:-1].strip()}")
    return "\n".join([*chances[:3], *reversed(out[-6:])])


def compare(now: Played, was: Played) -> dict[str, list[str]]:
    """What is different on the floor, by what it shows. Empty when nothing is."""

    def shift(what: str, a: dict[str, int], b: dict[str, int]) -> list[str]:
        # chance plays along: agents wander another way after any change
        return [
            f"{what} {k}: {b.get(k, 0)} times, {a.get(k, 0)} before"
            for k in sorted({*a, *b})
            if (not a.get(k)) != (not b.get(k)) and max(a.get(k, 0), b.get(k, 0)) > 2
        ]

    out = {
        STOPS: [
            f"{x}. The first time: {now.examples.get(k, '')}"
            for k in now.stops
            for x in shift("agents stopped beside a", {k: was.stops.get(k, 0)}, {k: now.stops[k]})
        ],
        POSES: shift("agents took the", was.poses, now.poses),
        # they may have stopped at a lamp by chance before: three good drafts were refused for it
        THINGS: shift("changed about the things:", was.fields, now.fields),
    }
    out[STOPS] += shift("changed with an agent standing there: a", was.did, now.did)
    # two drafts passed whose swaps were undone at once: all that was seen was one reset
    if len(now.pictures) > len(was.pictures) + 2:
        old, new = sum(was.pictures), sum(now.pictures)
        out[PICTURES] = [f"another picture was shown in a frame {new} times, {old} before"]
    less = []
    if now.steps * 2 < was.steps:
        less.append("the agents walk less than half as much as before")
    if now.framed < was.framed:
        less.append(f"only {now.framed} frames show a picture at the end, {was.framed} before")
    out["less"] = less
    return {k: v for k, v in out.items() if v}


_USED = "something is seen to happen at this, with an agent beside it: "


def shows(src: Path) -> list[str]:
    """What a plan can promise. Of flowers, stove and globe, two of three drafts left one out."""
    return [*SHOWS, *(_USED + x for x in play(src).props)]


def _endless(now: Played, was: Played) -> str:
    """In one that passed, the fire flared up in every frame until the agent left again."""
    for k, times in now.did.items():
        if times > 10 * max(was.did.get(k, 0), now.stops.get(k, 0), 3):
            return (
                f"at a {k}, something happened {times} times in ten minutes, and agents came "
                f"{now.stops.get(k, 0)} times: it goes on in every frame. Do it once for each "
                "visit, in the last part of sendTo, and not in a function that runs every frame"
            )
    return ""


def _alike(expects: list[str], now: Played, was: Played, base: Path) -> str:
    """The first pull request for "flowers get watered, the fire flares up, or the globe spins"
    had the same red sparks at all three."""
    names = [x.removeprefix(_USED) for x in expects if _USED in x]
    # what was seen there before the change is not what the change does
    kinds = {tuple(sorted({*now.how.get(x, [])} - {*was.how.get(x, [])})) for x in names}
    if len(names) < 2 or len(kinds) > 1:
        return ""
    [same] = kinds
    code = "".join(text for _, text in _page(base))
    if all(f'"{x}"' in code or re.search(rf"\.{re.escape(x)}\b", code) for x in same):
        return ""  # as plants and flowers, which are both watered
    return (
        f"the same is seen at each of them ({', '.join(same)}), and not what was asked for. "
        "happens(t) shows at the thing t what using that kind does"
    )


def _unused(expects: list[str], now: Played, was: Played) -> str:
    wanted = [x.removeprefix(_USED) for x in expects if x.startswith(_USED)]
    # what flowers at one place, and agents at their desks give off, was there before
    if not (missed := [x for x in wanted if now.did.get(x, 0) <= 2 * was.did.get(x, 0)]):
        return ""
    names = ", ".join(f'"{x}"' for x in wanted)
    return (
        f"with an agent beside it, nothing was seen to happen in ten minutes at: "
        f"{', '.join(missed)}. A speech bubble doesn't count: it has to change, shake or give off "
        f"something. Is it chosen often enough? pick(things) takes any of all {len(now.props)} "
        f"kinds, so choose from things.filter(t => [{names}].includes(t.prop))"
    )


def _crowded(now: Played, was: Played) -> str:
    """One draft sent somebody to a frame every 0.3 seconds. Everything asked for was seen, and
    the agents did nothing else any more."""
    total, before = sum(now.stops.values()), sum(was.stops.values())
    for k, times in now.stops.items():
        if times * 2 > total and was.stops.get(k, 0) * 4 < before:
            return (
                f"{times} of {total} times that an agent stopped somewhere was at a {k}, so they "
                "hardly do anything else now. Make it much rarer: about once a minute, all agents "
                "together"
            )
    return ""


def promised(shows: list[str], problem: str) -> list[str]:
    """What has to be seen. For a lamp to be switched off, a model promised other pictures."""
    about = re.search(r"pictur|frame|\bart|paint|photo|drawing|image|poster", problem, re.I)
    return [x for x in dict.fromkeys(shows) if about or x != PICTURES]


def shapes(src: Path) -> str:
    """What the things and agents on the floor look like in the code: drafts guessed `t.type`."""
    if not can(src):
        return ""
    ran = play(src, 1)
    return (
        "What it works with, as it is while running:\n"
        + "\n".join(ran.shapes)
        + f"\nEvery `prop` that a thing here has: {', '.join(ran.props)}."
        + "\nIn a walker, `a` is what the server says, and new every 5 seconds: what is written on "
        "w.a, such as w.a.activity, is lost. The page keeps its own notes on w.\n"
        f"{HOW_IT_WORKS}. Poses that are drawn, others look like standing: "
        + ", ".join(sorted(_drawn(src)))
    )


@dataclass
class Trial:
    """What a change has to show when the floor runs with it, and what it did."""

    expects: list[str] = field(default_factory=list)  # of SHOWS
    seen: str = ""
    wrong: str = ""
    proven: bool = False  # everything expected was seen, and the agents walk as before
    remarks: list[str] = field(default_factory=list)  # of the reviewer, for the user

    def run(self, src: Path, base: Path) -> str:
        """Runs both, and says what is different: facts for the reviewer."""
        self.seen, self.wrong, self.proven, self.remarks = "", "", False, []
        if not can(src):
            return ""
        found = compare(play(src), play(base))
        lines = [f"- {x}" for v in found.values() for x in v]
        self.seen = "\n".join(lines) or "nothing was different"
        why = unset(src, base)
        if missed := [x for x in self.expects if x in SHOWS and x not in found]:
            lacks = (
                "it ran for ten minutes, and this should have happened at least 3 times but didn't"
            )
            why = why or f"{lacks}: {'; '.join(missed)}"
        ran = play(src)
        why = (
            why
            or _endless(ran, play(base))
            or _unused(self.expects, ran, play(base))
            or _alike(self.expects, ran, play(base), base)
            or _crowded(ran, play(base))
        )
        if not why and {PICTURES, STOPS} <= {*self.expects} and ran.alone * 2 > sum(ran.pictures):
            why = (
                f"of {sum(ran.pictures)} times that a picture changed, no agent was at a frame "
                f"{ran.alone} times: it has to change while the agent that came for it stands there"
            )
        if not why and PICTURES in self.expects and ran.places == 1 < ran.framed:
            why = (
                f"it was always the same frame, of {ran.framed}: things.find() gives the first one "
                'every time. Take any: pick(things.filter(t => t.prop === "frame"))'
            )
        if why and (dead := never(src, base)):
            why += f".\nOf the new code, this was:\n{dead}\nSo look at what would have to set it, "
            why += "or at how likely it is"
        self.wrong = f"{why}.\nDifferent from before: {self.seen}" if why else ""
        self.proven = bool(self.expects) and not why and "less" not in found
        return (
            "\nThe floor ran for ten minutes with idle agents, before and after the change. It "
            "measures where agents stop, their poses, what changes about the things, and which "
            f"pictures are shown in frames. Different:\n{self.seen}\nEvery name that the change "
            "uses is declared somewhere on the page: that was checked, so that is no damage.\n"
        )

    def damage(self, said: list[dict[str, str]]) -> list[str]:
        """What the reviewer is sure of. It sent back 8 good drafts of 6 trials because `things`
        or `pick` was "not defined": `page.unknown` has looked, and the floor ran with it."""
        sure = [d["what"] for d in said if d["happens"] == "for sure"]
        return [x for x in sure if not (self.seen and _UNDECLARED.search(x))]

    def told(self) -> str:
        """For whoever merges it."""
        if not self.seen:
            return ""
        lines = [x.split(". The first time:")[0] for x in self.seen.split("\n")]
        out = " It ran without a browser for ten minutes:\n" + "\n".join(lines) + "\n\n"
        if self.remarks:
            out += "The reviewer's remarks:\n" + "".join(f"- {r}\n" for r in self.remarks)
        return out
