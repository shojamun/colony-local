"""One change to Colony's code, by a local model: written, checked, sent back until it holds.

`Rewriter.change` works in a copy of the repo and leaves the finished change there. Checked by
code before anyone else looks: `surgery` (what it may not do), ruff, strict mypy, and that the
measured problem is gone. The changed code is never run here.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from colony import page, playtest
from colony.agents import extract_code
from colony.coding import acting, without_code
from colony.logs import EventLog
from colony.models import ChatMessage, ModelClient, TooLong
from colony.policy import check_command
from colony.schemas import Role
from colony.surgery import (
    MOST_COMPLEX,
    Piece,
    Refused,
    around,
    complex_functions,
    put,
    reaches,
    source,
)

ROLE = Role.EFFICIENCY
TRIES = 4  # drafts per function
TOOL_S = 300.0

_SAME = """- It must do exactly what it did. Move code into helpers as it is: every condition,
  call, number and text word for word, with the same variable names. Don't simplify or improve
  anything."""
_CHANGED = (
    """- Everything else calls it as before. Keep what it does and returns, apart from the task."""
)

_REWRITE = """You maintain Colony, a Python 3.12 app. Rewrite one function of `{path}`.

What is wrong:
{problem}

What to do:
{task}

The function `{name}`:
```python
{code}
```
Already in the file, for you to use:
```python
{around}
```
{context}
Rules:
- Reply with the whole new function in one ```python block. New helper functions{where} go in
  the same block, next to it. No imports, no classes, nothing else.
- Keep its name, arguments, types and decorators. Give every helper full type annotations.
{rule}
- Lines of at most 100 characters. Keep the comments that still apply."""

_PAGE = """You maintain Colony's dashboard: plain JavaScript that draws a pixel-art floor on a
canvas, without libraries. Rewrite {name}.

What is asked:
{problem}

What to do:
{task}

As it is now:
```js
{code}
```
Already in the file, for you to use:
```js
{around}
```
{when}
{context}
Rules:
- Reply with one ```js block, with the whole new {name}, and no other function that is already
  there: somebody else sees to those. New helper functions go in the same block,
  and so do lines of state, such as `let shift = 0;`. Nothing else.
- play.js and world.js share what is declared outside of functions. What one has, the other uses
  as it is, without declaring it again.
- Keep the first line of each. Everything else calls it as before: keep what it does, apart from
  the task.
- A function whose name starts with draw runs up to 60 times a second: it keeps no timers.
- {units}
- Use only what is shown here and what every browser has. No new requests to the
  server, no storage."""


def tool(repo: Path, args: list[str]) -> tuple[bool, str]:
    """ruff or mypy on the copy. `-P` keeps the copy's own files from being imported."""
    argv = [sys.executable, "-P", "-B", "-m", *args]
    check_command(ROLE, argv)
    try:
        done = subprocess.run(
            argv, cwd=repo, capture_output=True, text=True, encoding="utf-8", timeout=TOOL_S
        )
    except subprocess.TimeoutExpired:
        return False, f"{args[0]} took longer than {TOOL_S:.0f}s"
    return done.returncode == 0, (done.stdout + done.stderr).strip()


def _wrong_page(repo: Path, path: Path, before: str) -> str:
    after = path.read_text(encoding="utf-8")
    if further := page.reaches(before, after) or page.misused(before, after):
        return "; ".join(further)
    if new := set(page.unknown(path, after)) - set(page.unknown(path, before)):
        return f"nothing with this name exists on the page: {', '.join(sorted(new))}"
    node = shutil.which("node")
    if node is None:
        return "node isn't installed, so the page's code can't be checked"
    argv = [node, "--check", path.relative_to(repo).as_posix()]  # reads it, and doesn't run it
    check_command(ROLE, argv)
    done = subprocess.run(
        argv, cwd=repo, capture_output=True, text=True, encoding="utf-8", timeout=TOOL_S
    )
    return done.stderr.strip()[:800] if done.returncode else ""


def _wrong_floor(repo: Path, before: dict[Path, str]) -> str:
    if all(path.read_text(encoding="utf-8") == was for path, was in before.items()):
        return "it changes nothing"
    for path, was in before.items():
        if why := _wrong_page(repo, path, was):
            return why
    src = repo / "src/colony"
    if playtest.can(src) and (errors := playtest.play(src).errors):
        return "the floor ran for ten minutes with it, and this happened: " + "; ".join(errors)
    return ""


def kind(why: str) -> str:
    """What sort of failure it was, without what differs from one draft to the next."""
    said = re.sub(r"^\S+\.(?:js|py): [\w. ]+: ", "", why.split("\n")[0]).rstrip(". ")
    head, colon, parts = re.sub(r"\d+", "N", said).partition(": ")
    return head + colon + "; ".join(sorted(parts.split("; ")))


def too_complex(repo: Path) -> dict[Piece, int]:
    limit = f"lint.mccabe.max-complexity={MOST_COMPLEX}"
    args = ["ruff", "check", "src/colony", "--isolated", "--no-cache", "--select", "C901"]
    _, said = tool(repo, [*args, "--config", limit, "--output-format", "json"])
    return complex_functions(repo / "src/colony", said[: said.rfind("]") + 1])


def when(src: Path, piece: Piece) -> str:
    """What the floor offers, and when this function of it runs."""
    if not piece.is_page:
        return ""
    folder = (src / piece.path).parent
    offers = "\n".join(page.outline(folder / f) for f in page.FLOOR if (folder / f).is_file())
    runs = page.callers(src / piece.path, piece.name)
    return f"When it runs:\n{runs}\n\n{playtest.shapes(src)}\n\nTo call:\n{offers}"


@dataclass(frozen=True)
class Task:
    piece: Piece
    problem: str
    todo: str
    same: bool = True  # it must behave exactly as before
    left: Callable[[Path], str] = lambda _: ""  # what of the problem is still there


@dataclass
class Rewriter:
    client: ModelClient
    log: EventLog
    models: tuple[str, ...]  # they take turns: another model makes other mistakes

    def _draft(self, model: str, messages: list[ChatMessage]) -> str:
        out = acting(without_code(self.client), ROLE.value).chat(
            model, messages, max_tokens=5000, temperature=0.3
        )
        self.log.emit(
            "model.call",
            agent=ROLE.value,
            model=model,
            latency_ms=out.latency_ms,
            load_ms=out.load_ms,
            tokens_in=out.tokens_in,
            tokens_out=out.tokens_out,
            truncated=out.truncated,
        )
        if out.truncated:
            raise Refused("your reply was cut off: it was too long")
        return extract_code(out.text)

    def change(self, repo: Path, task: Task, context: str = "", *more: Task) -> str:
        """Leaves the change in `repo` and returns "", or leaves nothing and says why not. `more`
        functions of the page go in the same reply: written one by one, the first noted
        `w.swapping` and the second waited for `w.a.activity`."""
        src, both = repo / "src/colony", [task, *more]
        path = src / task.piece.path
        files = {src / t.piece.path: "" for t in both}
        files = {f: f.read_text(encoding="utf-8") for f in files}
        before = files[path]
        told = when(src, task.piece)

        def prompt(room: bool) -> str:
            if not task.piece.is_page:
                return _REWRITE.format(
                    path=task.piece.path,
                    name=task.piece.name,
                    problem=task.problem,
                    task=task.todo,
                    code=source(src, task.piece),
                    around=around(src, task.piece),
                    context=context,
                    rule=_SAME if task.same else _CHANGED,
                    where=" (as methods with self)" if task.piece.indent else "",
                )
            return _PAGE.format(
                name=" and ".join(f"`{t.piece.name}` of {t.piece.path}" for t in both),
                problem=task.problem,
                task="\n".join(f"- `{t.piece.name}`: {t.todo}" for t in both),
                code="\n\n".join(source(src, t.piece) for t in both),
                around="\n".join({t.piece.path: around(src, t.piece) for t in both}.values()),
                context=context,
                when=told if room else "",
                units=page.UNITS,
            )

        lang, why = "js" if task.piece.is_page else "python", ""
        for model in self.models:
            messages: list[ChatMessage] = [{"role": "user", "content": prompt(True)}]
            for _ in range(TRIES // len(self.models)):
                code = ""
                try:
                    code = self._draft(model, messages)
                    texts = page.split(code, [t.piece.name for t in both]) if more else {}
                    for t in both:
                        put(src, t.piece, texts.get(t.piece.name, code), same=t.same)
                    page_ = task.piece.is_page
                    why = (
                        _wrong_floor(repo, files)
                        if page_
                        else self._wrong(repo, path, before, task)
                    )
                except Refused as e:
                    why = str(e)
                except TooLong:  # start over, with less to read
                    why = why or "there is more to read than a model can take in"
                    messages = [{"role": "user", "content": prompt(False)}]
                    continue
                self.log.emit(
                    "builder.draft", agent=ROLE.value, model=model,
                    piece=" and ".join(str(t.piece) for t in both),
                    ok=not why, why=why[:400],
                )  # fmt: skip
                if not why:
                    return ""
                for f, was in files.items():
                    f.write_text(was, encoding="utf-8", newline="\n")
                messages = [
                    messages[0],
                    {"role": "assistant", "content": f"```{lang}\n{code}\n```"},
                    {"role": "user", "content": f"Refused: {why[:1500]}\nFix that. Reply with "
                                                "everything again, whole, in one block."},
                ]  # fmt: skip
        return why

    def _wrong(self, repo: Path, path: Path, before: str, task: Task) -> str:
        rel = path.relative_to(repo).as_posix()
        tool(repo, ["ruff", "check", "--fix", "-q", rel])
        tool(repo, ["ruff", "format", "-q", rel])
        after = path.read_text(encoding="utf-8")
        if after == before:
            return "it changes nothing"
        if further := reaches(before, after):
            return "; ".join(further)
        ok, said = tool(repo, ["ruff", "check", "--output-format", "concise", rel])
        if not ok:
            return said
        if left := task.left(repo):
            return left
        ok, said = tool(repo, ["mypy"])
        return "" if ok else said
