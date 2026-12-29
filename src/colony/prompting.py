"""Rewriting what the agents are told: plans for it, the new text, and trying it out.

The coach (`coach`) decides which team needs it and whether a rewrite is better. This module
does the words, guided by `playbooks/prompt_engineer.md`:

plan     what the misses have in common, and up to three different ideas against it
write    the whole new prompt for one idea
checked  what a rewrite may never do: lose a placeholder or a field, grow a lot, quote a test
wearing  the program runs with the new text for one case; nothing is saved
splice   the new text put into the source, for the pull request

A prompt is text, so trying one runs no new code.
"""

from __future__ import annotations

import ast
import importlib
import json
import re
import textwrap
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from string import Formatter
from typing import Any

from colony.agents import extract_code
from colony.coding import acting
from colony.models import ChatMessage
from colony.store import Store
from colony.studio.desk import Desk, form, listed, text

BRIEF = files("colony").joinpath("playbooks/prompt_engineer.md").read_text(encoding="utf-8")
IDEAS = 3  # for one team at a time
GROWS = 1.4  # times as long as before (an example or a field to think in takes room), at most,
ROOM = 200  # or this many characters more, for the short ones
SHRINKS = 0.5
WIDTH = 98
KEY = "ai-"
PROVEN_KEY = "proven:"


# words any prompt may use, whatever is in the tests
PLAIN = frozenset(
    re.findall(
        r"\w+",
        """
    about after also another answer before both colour different draw each every exactly
    find first following from give have help into just know last like list long look make
    more most much need number only other people piece question same several short should
    show single some subject such tell text than that their them then there these they
    thing this those three topic under what when where which while with word words work
    write year your
    case cases check empty example function input output raise raises result results return
    returns rule rules step steps test tests value values
""",
    )
)


@dataclass(frozen=True)
class Prompt:
    """A prompt in the source, such as `crew._SPLIT`."""

    name: str

    @property
    def module(self) -> str:
        return "colony." + self.name.rpartition(".")[0]

    @property
    def constant(self) -> str:
        return self.name.rpartition(".")[2]

    @property
    def path(self) -> str:
        """Relative to src/colony."""
        return self.name.rpartition(".")[0].replace(".", "/") + ".py"

    def now(self) -> str:
        return str(getattr(importlib.import_module(self.module), self.constant))


@dataclass(frozen=True)
class Idea:
    """One way to make one prompt better."""

    key: str  # on the board
    unit: str
    prompt: str
    title: str
    cause: str
    change: str


_PLAN = """{brief}

The team: it {does}.
On fixed test requests it does {right} of {of} right.

Its prompts, as they are in the program:
{prompts}

What went wrong:
{misses}

What goes right, and must stay right:
{hits}
{tried}
Plan up to {ideas} changes. Each must be a different idea, not the same one in other words, and is
tried by itself against all tests. Best chance first.
- seen: from what the agents wrote, where it first went wrong in each miss, and what the misses
  have in common
- plans: for each
  - prompt: which prompt to change
  - cause: the words in it, or missing from it, that lead to this
  - change: exactly what to take out, put in or move, and the new words
  - risk: which request that goes right now could go wrong, and what in the change prevents it
  - title: the change in at most ten words"""

_WRITE = """{brief}

Rewrite this prompt. The team {does}.
```
{now}
```

What is wrong: {cause}
The change to make: {change}

Make this change and no other. Keep the rest word for word, unless the change makes it untrue or
unneeded. {limits}
Reply with the whole new prompt in one ``` block, and nothing else."""


def _shown(results: list[tuple[str, str]]) -> str:
    return "\n".join(f"- They asked: {asked}\n  Result: {got}" for asked, got in results)


def plan(
    desk: Desk,
    unit: str,
    does: str,
    prompts: tuple[str, ...],
    misses: list[tuple[str, str]],
    hits: list[tuple[str, str]],
    score: tuple[int, int],
    tried: list[str],
    stamp: str,
) -> list[Idea]:
    one = form(
        {
            "prompt": {"type": "string", "enum": list(prompts)},
            "cause": text(400),
            "change": text(900),
            "risk": text(300),
            "title": text(90),
        }
    )
    asked = _PLAN.format(
        brief=BRIEF,
        does=does,
        right=score[0],
        of=score[1],
        prompts="\n\n".join(f"{p}:\n```\n{Prompt(p).now()}\n```" for p in prompts),
        misses=_shown(misses),
        hits=_shown(hits),
        tried="\nTried before, and why each was dropped:\n" + "\n".join(f"- {t}" for t in tried)
        if tried
        else "",
        ideas=IDEAS,
    )
    said = desk.ask(
        "efficiency", asked, form({"seen": text(600), "plans": listed(one, 1, IDEAS)}), 2500
    )
    return [
        Idea(
            f"{KEY}{unit}-{stamp}-{n}",
            unit,
            p["prompt"],
            p["title"].strip() or f"Change {p['prompt']}",
            p["cause"],
            f"{p['change']}\nMind: {p['risk']}",
        )
        for n, p in enumerate((said or {}).get("plans", []), 1)
    ]


def write(desk: Desk, idea: Idea, does: str, tests: list[str]) -> tuple[str, str]:
    """(the new prompt, "") or ("", why there is none)."""
    now = Prompt(idea.prompt).now()
    limits = f"At most {_most(now)} characters; it has {len(now)}."
    messages: list[ChatMessage] = [
        {
            "role": "user",
            "content": _WRITE.format(
                brief=BRIEF, does=does, now=now, cause=idea.cause, change=idea.change, limits=limits
            ),
        }
    ]
    why = ""
    for _ in range(3):
        out = acting(desk.client, "efficiency").chat(
            desk.model, messages, max_tokens=2500, temperature=0.4
        )
        desk.log.emit(
            "model.call",
            agent="efficiency",
            model=desk.model,
            latency_ms=out.latency_ms,
            tokens_in=out.tokens_in,
            tokens_out=out.tokens_out,
        )
        fence = re.search(r"```\w*\n(.*?)\n?```", out.text, re.DOTALL)
        new = _wrapped((fence[1] if fence else extract_code(out.text)).strip("\n"), now)
        if not (why := checked(now, new, tests)):
            return new, ""
        messages = [
            messages[0],
            {"role": "assistant", "content": f"```\n{new}\n```"},
            {"role": "user", "content": f"Refused: {why}. Fix that and reply with all of it."},
        ]
    return "", why


def _wrapped(new: str, old: str) -> str:
    """Lines short enough for the source. Done before it is tested: this is what gets tested."""
    blocks: list[list[str]] = []  # a point with the lines that go on from it
    for line in new.split("\n"):
        goes_on = blocks and line.startswith(" ") and not re.match(r"\s*- ", line)
        if goes_on and blocks[-1][0].strip():
            blocks[-1].append(line)
        else:
            blocks.append([line])
    out: list[str] = []
    for b in blocks:
        if max(map(len, b)) <= WIDTH:
            out += b
            continue
        left = " " * (len(b[0]) - len(b[0].lstrip()))
        inner = left + "  " if re.match(r"\s*- ", b[0]) else left
        words = " ".join(x.strip() for x in b)
        out += textwrap.wrap(
            left + words, WIDTH, subsequent_indent=inner, break_long_words=False,
            break_on_hyphens=False,
        )  # fmt: skip
    made = "\n".join(line.rstrip() for line in out)
    return "\n" + made if old.startswith("\n") else made


def _slots(prompt: str) -> Counter[str]:
    return Counter(f"{n}!{c}:{s}" for _, n, s, c in Formatter().parse(prompt) if n is not None)


def _form_fields(prompt: str) -> set[str]:
    return set(re.findall(r"^\s*- (\w+): ", prompt, re.MULTILINE))


def runs(words: str, n: int = 5) -> set[tuple[str, ...]]:
    every = re.findall(r"\w+", words.casefold())
    return {tuple(every[i : i + n]) for i in range(len(every) - n + 1)}


def _most(old: str) -> int:
    return max(int(len(old) * GROWS), len(old) + ROOM)


def checked(old: str, new: str, tests: list[str]) -> str:
    """Why this can't replace the old prompt, or ""."""
    try:
        slots = _slots(new)
    except ValueError as e:
        return f"a brace is wrong: {e}"
    if set(slots) != set(_slots(old)):
        want = " ".join("{" + s.split("!")[0] + "}" for s in sorted(_slots(old)))
        return f"it must have exactly these placeholders: {want}"
    if lost := sorted(_form_fields(old) - _form_fields(new)):
        return f"it no longer explains these fields of the form: {', '.join(lost)}"
    if not SHRINKS * len(old) <= len(new) <= _most(old):
        return f"it has {len(new)} characters, the old one {len(old)}"
    if '"""' in new or "\\" in new:
        return "it may not contain backslashes or triple quotes"
    if "\n".join(new.split()) == "\n".join(old.split()):
        return "nothing changed"
    fresh = runs(new) - runs(old)
    if any(fresh & runs(t) for t in tests):
        return "it repeats one of the test requests"
    asked = Counter(w for t in tests for w in _telling(t))
    if hints := sorted(w for w in _telling(new) - _telling(old) - _telling(BRIEF) if w in asked):
        return (
            "these words come from the tests, so they may not be in it, even if the change has "
            f"them. Use a different example, or none: {', '.join(hints)}"
        )
    return ""


def _telling(words: str) -> set[str]:
    """The words that say what a text is about."""
    return {w for w in re.findall(r"[a-z]{4,}", words.casefold()) if w not in PLAIN}


@contextmanager
def wearing(prompt: str, new: str) -> Iterator[None]:
    """The program as it would be with this prompt."""
    p = Prompt(prompt)
    module, old = importlib.import_module(p.module), p.now()
    setattr(module, p.constant, new)
    try:
        yield
    finally:
        setattr(module, p.constant, old)


def splice(source: str, constant: str, old: str, new: str) -> str:
    """The source with the new text. Raises ValueError if the prompt isn't what was tested."""
    for node in ast.parse(source).body:
        if (
            isinstance(node, ast.Assign)
            and [ast.unparse(t) for t in node.targets] == [constant]
            and isinstance(node.value, ast.Constant)
            and node.value.value == old
        ):
            v = node.value
            lines = source.split("\n")
            assert v.end_lineno is not None and v.end_col_offset is not None
            # offsets count bytes
            head = lines[v.lineno - 1].encode()[: v.col_offset].decode()
            tail = lines[v.end_lineno - 1].encode()[v.end_col_offset :].decode()
            lines[v.lineno - 1 : v.end_lineno] = f'{head}"""{new}"""{tail}'.split("\n")
            made = "\n".join(lines)
            assert new in [
                n.value.value
                for n in ast.parse(made).body
                if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
            ]
            return made
    raise ValueError(f"{constant} isn't the text that was tested")


# --- what was proven, for the builder -------------------------------------------------------------


@dataclass(frozen=True)
class Proven:
    prompt: str
    old: str
    new: str
    why: str  # "7 cases better, 0 worse"
    cases: list[str]  # what changed, case by case
    ts: float


def keep(store: Store, key: str, p: Proven) -> None:
    store.kv_set(PROVEN_KEY + key, json.dumps(p.__dict__))


def proven(store: Store, key: str) -> Proven | None:
    raw = store.kv_get(PROVEN_KEY + key)
    return Proven(**dict[str, Any](json.loads(raw))) if raw else None


def put(src: Path, p: Proven) -> None:
    path = src / Prompt(p.prompt).path
    made = splice(path.read_text(encoding="utf-8"), Prompt(p.prompt).constant, p.old, p.new)
    path.write_text(made, encoding="utf-8", newline="\n")
