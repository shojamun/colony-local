"""Changing the page's code: what `surgery` is for Python, for the scripts that draw the floor.

Only functions, in the two files that draw. The chat, the connection and the inspector aren't
open to it. Nothing here runs the code: node reads it, and says whether it is well formed.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from pathlib import Path

FLOOR = ("play.js", "world.js")
STATIC = "dashboard/static"
MOST_WIDE = 240  # characters in a line: the page's own go up to about that

_START = re.compile(r"^(?:async )?function (\w+)\(")
_STATE = re.compile(r"^(?:const|let) \w+ = (?:[^{}]*|\{\});\s*(?://.*)?$")
_NAMES = re.compile(r"^(?:async )?(?:function|const|let|var|class) (.*)", re.M)
# without it, "every 10 seconds" became every 10000 of them
UNITS = "time, now, clock and dt are in seconds there. Only Date.now() is in milliseconds."
_NAME = re.compile(r"(?:^|, )(\w+)(?= ?[=(,;]|$)")
# asking a server, keeping things, running text as code, putting text in the page as code
_WATCHED = re.compile(
    r"\b(?:fetch|post|getJson|XMLHttpRequest|WebSocket|EventSource|sendBeacon|Worker|importScripts"
    r"|import|require|eval|Function|constructor|innerHTML|outerHTML|insertAdjacentHTML|srcdoc|write"
    r"|localStorage|sessionStorage|indexedDB|cookie|kept|location|open|window|globalThis|self|parent"
    r"|top|Image|src|href|action|submit|https?|while)\b"
)


_TEXTS = re.compile(r"""`(?:\\.|[^`\\])*`|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'""")
_WORD = re.compile(r"(?<![\w$.])(?<!\d)([A-Za-z_$][\w$]*)(?![\w$])(?!\s*:)")
# called, or handed to something that calls it, as in `forEach(updateWalker)`
_CALLED = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)(?=\(|\)|, \d)")
# what a function or a line declares: its takings, and what stands before an =, of or in
_DECLARED = re.compile(
    r"function\s*\w*\s*\(([^)]*)\)|\(([^()]*(?:\([^()]*\)[^()]*)*)\)\s*=>|(\w+)\s*=>"
    r"|\b(?:let|const|var)\s+([^=;]+?)\s*(?:=|;|\bof\b|\bin\b)|(\w+)\s*=(?![=>])|[\[{]([\w$\s,:]+)[\]}]\s*=(?![=>])|catch\s*\((\w+)\)"
)
_BUILT_IN = set(
    """AbortSignal Array Boolean Date Error EventSource Image Infinity Intl JSON Map Math NaN
    Number Object Path2D Promise RegExp ResizeObserver Set String Symbol URLSearchParams
    WeakMap WeakSet addEventListener arguments async await break cancelAnimationFrame
    case catch clearInterval clearTimeout confirm console const continue default delete
    devicePixelRatio do document else encodeURIComponent false fetch finally for
    function getComputedStyle if in innerHeight innerWidth instanceof isFinite isNaN let
    localStorage location matchMedia new null of parseFloat parseInt performance
    requestAnimationFrame return setInterval setTimeout structuredClone switch this
    throw true try typeof undefined var void while window""".split()  # noqa: SIM905
)


class NotAllowed(Exception):
    """Why this can't go into the page."""


def functions(text: str) -> list[tuple[str, int, int]]:
    """(name, first line, last line) of each function, counted from 1."""
    lines, out = text.split("\n"), []
    for n, line in enumerate(lines):
        if not (m := _START.match(line)):
            continue
        last = n
        if line.count("{") != line.count("}"):
            ends = (i for i in range(n + 1, len(lines)) if lines[i].startswith("}"))
            last = next(ends, len(lines) - 1)
        out.append((m[1], n + 1, last + 1))
    return out


def about(path: Path) -> str:
    """The first sentence of the comment at its top."""
    lines = path.read_text(encoding="utf-8").split("\n")
    said = " ".join(x[2:].strip() for x in lines[:6] if x.startswith("//"))
    return said.split(". ")[0]


def outline(path: Path) -> str:
    """The first line of each function, with what is said about it."""
    lines = path.read_text(encoding="utf-8").split("\n")
    heads = [lines[a - 1] for _, a, _ in functions("\n".join(lines))]
    heads = [re.sub(r"\{(?:(?!//).)*", "", h, count=1).strip()[:110] for h in heads]
    return f"{path.name}: {about(path)}. {UNITS}\n" + "".join(f"  {h}\n" for h in heads)


def taken(folder: Path) -> set[str]:
    """Names at the top of any script: they share one space, and a second one stops the page."""
    out: set[str] = set()
    for f in [*folder.glob("*.js"), folder / "index.html"]:
        if f.is_file():
            for m in _NAMES.finditer(f.read_text(encoding="utf-8")):
                out |= set(_NAME.findall(m[1]))
    return out


def around(path: Path) -> str:
    """What stands loose at the top of the file."""
    text = path.read_text(encoding="utf-8")
    loose = [x[:200] for x in text.split("\n") if x.startswith(("const ", "let "))]
    return "\n".join(loose)


def put(path: Path, name: str, new: str) -> None:
    """Replace a function by `new`: the same one, helpers, and lines of state such as
    `let shift = 0;`. Raises NotAllowed."""
    text = path.read_text(encoding="utf-8")
    new = new.strip("\n")
    given = functions(new)
    inside = {n for _, a, b in given for n in range(a, b + 1)}
    state = []
    for n, line in enumerate(new.split("\n"), 1):
        if n in inside or not line.strip() or line.startswith("//"):
            continue
        if not _STATE.match(line):
            raise NotAllowed(f"functions and lines like `let shift = 0;` only, not: {line[:80]}")
        state.append(line.split()[1])
    names = [n for n, _, _ in given]
    if names.count(name) != 1:
        raise NotAllowed(f"the reply must contain `function {name}` exactly once")
    made = [n for n in [*names, *state] if n != name]
    if clash := sorted((set(made) & taken(path.parent)) | {n for n in made if made.count(n) > 1}):
        raise NotAllowed(
            f"these names are already in use: {', '.join(clash)}. The scripts share what is "
            "declared outside of functions, so leave these out of the reply: what is there stays, "
            f"and `{name}` can use it"
        )
    first, last = next((a, b) for n, a, b in functions(text) if n == name)
    lines = text.split("\n")
    head = new.split("\n")[given[names.index(name)][1] - 1]
    if head.split("{")[0].strip() != lines[first - 1].split("{")[0].strip():
        raise NotAllowed(f"keep the first line of `{name}`: {lines[first - 1].split('{')[0]}")
    if wide := [x for x in new.split("\n") if len(x) > MOST_WIDE]:
        raise NotAllowed(f"a line is longer than {MOST_WIDE} characters: {wide[0][:60]}")
    lines[first - 1 : last] = new.split("\n")
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def split(new: str, names: list[str]) -> dict[str, str]:
    """A reply with several of the functions asked for, as one text for each to `put`. What isn't
    one of them, such as helpers and state, goes with the first."""
    lines, own = new.strip("\n").split("\n"), dict[int, str]()
    for name, a, b in functions("\n".join(lines)):
        if name in names[1:]:
            own |= dict.fromkeys(range(a, b + 1), name)
    out = {n: list[str]() for n in names}
    for n, line in enumerate(lines, 1):
        out[own.get(n, names[0])].append(line)
    return {n: "\n".join(x) for n, x in out.items()}


def unknown(path: Path, code: str) -> list[str]:
    """Names in `code` that nothing declares. `node --check` accepts them, and then the floor stops
    with the first frame that gets there: a change once asked `agents`, which there isn't."""
    bare = _TEXTS.sub('""', _code(code))
    known = _BUILT_IN | taken(path.parent)
    for groups in _DECLARED.findall(bare):
        for said in groups:
            known |= set(re.findall(r"[\w$]+", said))
    return sorted(set(_WORD.findall(bare)) - known)


def callers(path: Path, name: str, levels: int = 3) -> str:
    """Who calls it, with the line, and who calls those: so when it runs."""
    calls = dict[str, list[tuple[str, str]]]()
    for f in (*(path.parent / x for x in FLOOR), path.parent / "index.html"):
        text = f.read_text(encoding="utf-8") if f.is_file() else ""
        lines, inside = text.split("\n"), dict[int, str]()
        for n, a, b in functions(text):
            inside |= dict.fromkeys(range(a, b + 1), n)
        for i, line in enumerate(lines, 1):
            for word in set(_CALLED.findall(_TEXTS.sub('""', _code(line)))):
                if not line.startswith(f"function {word}("):
                    where = inside.get(i, f"{f.name}, outside of functions")
                    calls.setdefault(word, []).append((where, line.strip()[:150]))
    out, seen, level = list[str](), {name}, [name]
    for _ in range(levels):
        above = []
        for n in level:
            for where, line in calls.get(n, [])[:7]:
                out.append(f"- {n} is used in {where}: {line}")
                if where not in seen and "," not in where:
                    seen.add(where)
                    above.append(where)
        level = above
    return "\n".join(out[:14])


def reaches(before: str, after: str) -> list[str]:
    """How the new code reaches further than the old. Empty means it doesn't."""
    was, now = (Counter(_WATCHED.findall(_code(t))) for t in (before, after))
    return [
        f"it uses the word `{n}`, which is refused here in any new code, because pages reach other "
        "places with it. Is it only a name you chose? Then choose another"
        for n in sorted((now - was).keys())
    ]


# Mistakes that give no error: the floor runs on, and what was asked for never happens. Of 46
# drafts that were sent back, 18 made the first, 8 the second and 3 the third.
_SENT = (
    "`sendTo(w, now, [x, y], pose, seconds, () => { ... })` in think makes an idle agent walk "
    "there and stay, and runs the last part while it stands there. It is there already: only call "
    "it"
)
_MISUSED = (
    (
        re.compile(r"\.target\s*=(?!=)"),
        re.compile(r"\b(?:goTo|sendTo)\(|\.path\s*=(?!=)"),
        f"setting `.target` moves nobody, it is only goTo's note of where someone goes. {_SENT}",
    ),
    (
        re.compile(r"\.a\.\w+\s*=(?!=)"),
        None,
        "the server's news replaces w.a every 5 seconds, so what is written on it is lost, and an "
        f"agent whose activity isn't idle doesn't think. Note it on w itself, or use this: {_SENT}",
    ),
    (
        re.compile(r"\bset(?:Timeout|Interval)\("),
        None,
        "a timer runs on when the agent has long been called away, and by another clock than the "
        f"floor's. Compare with `now`, or use this: {_SENT}",
    ),
    (
        re.compile(r"\b(?:rebuild|buildBackground|dressThings)\("),
        None,
        "rebuild() makes all things anew, as they were at first, so what was just noted on one, "
        "such as another picture or that it is off, is undone at once. Leave it out: everything is "
        "drawn anew in every frame, and shows what the things say now",
    ),
)
# they work, and are to be called: 31 answers of two trials were spent on changing sendTo
HELPERS = frozenset({"goTo", "sendTo", "happens"})
HOW_IT_WORKS = (
    f"To have an agent go somewhere and do something: {_SENT}. Setting w.target moves nobody, "
    "what is written on w.a is lost with the next news, and timers don't know when an agent "
    "arrives or is called away. `happens(t)` shows what using the thing t does, each kind its own. "
    "What is changed on a thing shows at once: rebuild() would undo it"
)


_PLANNED = (  # the same, in the words of a plan
    (re.compile(r"\bset(?:s|ting)?\b[^.;]{0,30}\bw\.a\.|\bw\.a\.\w+`? *=(?!=)"), 1),
    (re.compile(r"\bset(?:Timeout|Interval)\b"), 2),
    (re.compile(r"\brebuild\(|\b(?:calls?|calling) `?rebuild\b"), 3),
)


def misplanned(change: str) -> list[str]:
    """What no code can do right: a plan that said to set w.a.activity was tried 12 times."""
    return [_MISUSED[n][2] for wrong, n in _PLANNED if wrong.search(change)]


def misused(before: str, after: str) -> list[str]:
    """What the new lines take the floor for, and it isn't."""
    was, now = (_code(t).split("\n") for t in (before, after))
    match = difflib.SequenceMatcher(None, was, now, autojunk=False)
    ops = match.get_opcodes()
    new = "\n".join(x for t, _, _, a, b in ops if t != "equal" for x in now[a:b])
    return [
        why
        for wrong, right, why in _MISUSED
        if wrong.search(new) and not (right and right.search(new))
    ]


def _code(text: str) -> str:
    """Without comments that have a line or a line's end to themselves."""
    return re.sub(r"(?m)(^|\s)//.*$", "", text)
