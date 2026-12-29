"""Changing Colony's own code one function at a time, and what such a change may never do.

A local model rewrites a function it was shown in full; everything here is code that decides
whether the result may leave the PC. Nothing in this module runs the changed code: that happens
on GitHub's machines, never on the user's.

What is refused: files that hold Colony back (`KEPT`), and any change that reaches further than
the code did before (`reaches`): new imports, more file, program, web or database access, or
fewer of the calls that check the ground rules.
"""

from __future__ import annotations

import ast
import json
import re
import textwrap
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from colony import page
from colony.sandbox import ALLOWED_IMPORTS, BANNED_CALLS

# The ground rules, the sandbox, who may get in, what is spent, and what builds and starts Colony.
KEPT = frozenset(
    {"policy.py", "sandbox.py", "jail.py", "remote.py", "web.py", "budget.py", "coding.py"}
    | {"surgery.py", "builder.py", "github.py", "proposals.py", "wiring.py", "up.py", "gpu.py"}
    | {
        "update.py",
        "rewrite.py",
        "coach.py",
        "proof.py",
        "audit.py",
        "prompting.py",
        "scorecard.py",
        "page.py",  # what the page may not do, and the trial that judges a change to it
        "playtest.py",
    }
    | {"api.py", "__main__.py", "cli.py", "store.py", "models.py", "schemas.py"}
)
MOST_COMPLEX = 12  # paths through one function (ruff's C901)
MOST_LINES = 170  # what a local model can rewrite without losing something

_WATCHED = frozenset(
    BANNED_CALLS
    | {"os", "sys", "subprocess", "shutil", "socket", "ctypes", "importlib", "environ", "httpx"}
    | {"write_text", "write_bytes", "unlink", "rmdir", "rmtree", "rename", "replace", "remove"}
    | {"mkdir", "touch", "chmod", "symlink_to", "hardlink_to", "system", "popen", "Popen"}
    | {"run", "spawn", "startfile", "kill", "execute", "executescript", "kv_set", "kv_delete"}
    | {"post", "put", "patch", "delete", "request", "urlopen", "Thread", "Process"}
)
_CHECKS = re.compile(r"^_?check_|^allowed$|^paused$|^busy$|PolicyViolation")


class Refused(Exception):
    """The change may not be made. The text says why, to the model that made it."""


@dataclass(frozen=True)
class Piece:
    """A function or method: what gets replaced as a whole."""

    path: str  # relative to src/colony, e.g. "floor/art.py"
    name: str  # "collect" or "Floor._together"
    first: int
    last: int
    indent: int

    def __str__(self) -> str:
        return f"{self.path}: {self.name}"

    @property
    def is_page(self) -> bool:
        return self.path.endswith(".js")


type Def = ast.FunctionDef | ast.AsyncFunctionDef


def _defs(tree: ast.Module) -> list[tuple[str, Def]]:
    out: list[tuple[str, Def]] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            out.append((node.name, node))
        elif isinstance(node, ast.ClassDef):
            out += [
                (f"{node.name}.{m.name}", m)
                for m in node.body
                if isinstance(m, ast.FunctionDef | ast.AsyncFunctionDef)
            ]
    return out


def pieces(src: Path, names: list[str]) -> list[Piece]:
    """What may be rewritten in the modules with these file names."""
    out = []
    for path in sorted(src.rglob("*.py")):
        if path.name not in names or path.name in KEPT:
            continue
        for name, d in _defs(ast.parse(path.read_text(encoding="utf-8"))):
            first = min([d.lineno, *(x.lineno for x in d.decorator_list)])
            last = d.end_lineno or d.lineno
            if last - first < MOST_LINES:
                rel = path.relative_to(src).as_posix()
                out.append(Piece(rel, name, first, last, d.col_offset))
    for path in (src / page.STATIC / n for n in page.FLOOR if n in names):
        if path.is_file():
            rel = path.relative_to(src).as_posix()
            found = page.functions(path.read_text(encoding="utf-8"))
            out += [Piece(rel, name, a, b, 0) for name, a, b in found if b - a < MOST_LINES]
    return out


def _lines(text: str) -> list[str]:
    return text.split("\n")


def source(src: Path, p: Piece) -> str:
    lines = _lines((src / p.path).read_text(encoding="utf-8"))[p.first - 1 : p.last]
    return textwrap.dedent("\n".join(lines))


def around(src: Path, p: Piece) -> str:
    """What the function can use without importing it: the file's imports and its own names."""
    if p.is_page:
        return page.around(src / p.path)
    tree = ast.parse((src / p.path).read_text(encoding="utf-8"))
    names = [
        n.name
        for n in tree.body
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
    ]
    imports = [ast.unparse(n) for n in tree.body if isinstance(n, ast.Import | ast.ImportFrom)]
    return "\n".join(imports) + f"\n# also in this file: {', '.join(names)}"


def _signature(d: Def) -> str:
    returns = ast.unparse(d.returns) if d.returns else ""
    marks = ",".join(ast.unparse(x) for x in d.decorator_list)
    return f"{type(d).__name__} {marks} ({ast.unparse(d.args)}) -> {returns}"


def _words(node: ast.AST) -> set[str]:
    """Every text in the code, without docstrings: what it says, stores and looks for."""
    docs = {
        id(n.body[0].value)
        for n in ast.walk(node)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Module)
        and n.body
        and isinstance(n.body[0], ast.Expr)
    }
    return {
        n.value
        for n in ast.walk(node)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs
    }


def _tests(node: ast.expr) -> list[ast.expr]:
    """The single conditions a test is made of."""
    if isinstance(node, ast.BoolOp):
        return [t for v in node.values for t in _tests(v)]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _tests(node.operand)
    return [node]


def _facts(node: ast.AST, helpers: set[str], known: set[str]) -> set[str]:
    """What the code asks, calls and works out, word for word: moving code into helpers leaves
    that as it is. Left out is what moving adds: calls of the helpers, and looking at what one
    gave back, under a name the old code didn't have. Order, and a `not` before a condition,
    are for the tests to notice."""
    found: list[ast.AST] = []
    types = [
        t
        for n in ast.walk(node)
        for t in (getattr(n, "annotation", None), getattr(n, "returns", None))
        if t is not None
    ]
    typing = {id(x) for t in types for x in ast.walk(t)}  # `str | None` works nothing out
    for n in ast.walk(node):
        if id(n) in typing:
            continue
        if isinstance(n, ast.If | ast.IfExp | ast.While):
            found += _tests(n.test)
        elif isinstance(n, ast.comprehension):
            found += [t for i in n.ifs for t in _tests(i)]
        elif isinstance(n, ast.Call | ast.BinOp | ast.Compare | ast.AugAssign | ast.Raise):
            found.append(n)
    out = set()
    for n in found:
        names = {x.id for x in ast.walk(n) if isinstance(x, ast.Name)}
        attrs = {x.attr for x in ast.walk(n) if isinstance(x, ast.Attribute)}
        look = isinstance(n, ast.Name) or (
            isinstance(n, ast.Compare)
            and isinstance(n.left, ast.Name)
            and ast.unparse(n.comparators[0]) == "None"
        )
        if not (names | attrs) & helpers and not (look and not names & known):
            out.add(ast.unparse(n))
    return out


def _same(before: Def, after: ast.Module, helpers: set[str]) -> None:
    """Refuses new code that isn't the old code in other places."""
    known = {n.id for n in ast.walk(before) if isinstance(n, ast.Name)}
    known |= {n.arg for n in ast.walk(before) if isinstance(n, ast.arg)}
    was = _words(before) | _facts(before, helpers, known)
    now = _words(after) | _facts(after, helpers, known)
    if was != now:
        raise Refused(
            "it must do exactly what it did, so move the code as it is: the same conditions, "
            "calls and texts, word for word, with the same variable names.\n"
            f"Missing now: {sorted(was - now)[:6]}\nNot there before: {sorted(now - was)[:6]}"
        )


def put(src: Path, p: Piece, new: str, *, same: bool) -> None:
    """Replace the piece by `new`: the same function, and helpers it now uses. With `same`, it
    must do exactly what it did, only in other places."""
    path = src / p.path
    if p.is_page:
        try:
            return page.put(path, p.name, new)
        except page.NotAllowed as e:
            raise Refused(str(e)) from None
    text = path.read_text(encoding="utf-8")
    new = textwrap.dedent(new).strip("\n")
    try:
        tree = ast.parse(new)
    except SyntaxError as e:
        raise Refused(f"that isn't valid Python: {e.msg} (line {e.lineno})") from None
    own = p.name.rpartition(".")[2]
    given = [n for n in tree.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    if len(given) != len(tree.body):
        raise Refused("reply with functions only: no imports, classes or loose lines")
    if [d.name for d in given].count(own) != 1:
        raise Refused(f"the reply must contain `{own}` exactly once")
    there = dict(_defs(ast.parse(text)))
    before = there[p.name]
    after = next(d for d in given if d.name == own)
    if _signature(before) != _signature(after):
        raise Refused(f"keep the first line of `{own}` as it is: {_signature(before)}")
    home = p.name.rpartition(".")[0]
    taken = {n.rpartition(".")[2] for n in there if n.rpartition(".")[0] == home} - {own}
    if clash := sorted(taken & {d.name for d in given}):
        raise Refused(f"these names are already in use: {', '.join(clash)}")
    inner = [d.name for f in given for d in ast.walk(f) if isinstance(d, ast.FunctionDef)]
    had = [d.name for d in ast.walk(before) if isinstance(d, ast.FunctionDef)]
    if nested := sorted(set(inner) - {d.name for d in given} - set(had)):
        raise Refused(f"put helpers next to `{own}`, not inside it: {', '.join(nested)}")
    if same:
        _same(before, tree, {d.name for d in given} - {own})
    if p.indent and any(
        isinstance(n, ast.Constant | ast.JoinedStr) and (n.end_lineno or 0) > n.lineno
        for d in given
        for n in ast.walk(d)
        if not (isinstance(n, ast.Constant) and n.value == ast.get_docstring(d, clean=False))
    ):
        raise Refused("no texts over several lines in a method: moving them would change them")
    lines = _lines(text)
    lines[p.first - 1 : p.last] = _lines(textwrap.indent(new, " " * p.indent))
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


# --- what a change may never do ---------------------------------------------------------------


def _reach(tree: ast.Module) -> tuple[Counter[str], Counter[str], set[str]]:
    """(watched names, calls of checks, imports)"""
    watched: Counter[str] = Counter()
    checks: Counter[str] = Counter()
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imports |= {f"{node.module}.{a.name}" for a in node.names}
        name = (
            node.id
            if isinstance(node, ast.Name)
            else node.attr
            if isinstance(node, ast.Attribute)
            else ""
        )
        if name in _WATCHED or name.startswith("__"):
            watched[name] += 1
        if _CHECKS.search(name):
            checks[name] += 1
    return watched, checks, imports


def reaches(before: str, after: str) -> list[str]:
    """How the new code of a file reaches further than the old. Empty means it doesn't."""
    was, had, known = _reach(ast.parse(before))
    now, has, brought = _reach(ast.parse(after))
    fresh = {m for m in brought - known if m.split(".")[0] not in ALLOWED_IMPORTS}
    return [
        *(f"it uses `{n}` more often than before" for n in sorted((now - was).keys())),
        *(f"it leaves out a check: `{n}`" for n in sorted((had - has).keys())),
        *(f"it imports something new: {m}" for m in sorted(fresh)),
    ]


# --- what needs doing, measured -----------------------------------------------------------------


def complex_functions(src: Path, found: str) -> dict[Piece, int]:
    """Functions with too many paths through them, from ruff's JSON report."""
    out: dict[Piece, int] = {}
    every = {p.name for p in src.rglob("*.py")}
    all_pieces = pieces(src, sorted(every))
    for f in json.loads(found or "[]"):
        path = Path(f["filename"]).resolve().relative_to(src.resolve()).as_posix()
        row, score = int(f["location"]["row"]), re.search(r"\((\d+) >", f["message"])
        for p in all_pieces:
            if p.path == path and p.first <= row <= p.last and score:
                out[p] = max(out.get(p, 0), int(score[1]))
    return out
