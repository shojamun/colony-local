"""The test writer: acceptance tests from a spec, for code nobody has written yet.

It fills in cases (a call, and what it gives), and code turns them into pytest: a model that
writes test files itself can get the harness wrong as well as the answer. It never sees the
code, and the executor never sees the cases.

One wrong test sinks correct code, or bends it, and models are poor at checking each other's sums.
So a test is judged by running code: if versions by two models fail it with the same result, the
test is wrong (`disproved`).
"""

from __future__ import annotations

import ast
import contextlib
import json
from dataclasses import dataclass
from typing import Any

from colony.sandbox import check_code, run_python
from colony.schemas import Role
from colony.studio.desk import Desk, form, listed, text

MOST_CASES = 16
ERRORS = ("ValueError", "TypeError", "KeyError", "IndexError", "ZeroDivisionError")
CRASHED = (*ERRORS, "another error")

_WRITE = """You are the tester. You write acceptance tests for a Python module before it exists.

Module {module}. Its spec:
{spec}

Write 8 to {most} cases. Each has:
- rule: the words of the spec it tests
- call: one Python expression that calls the module's functions, e.g. f([1, 2], 3)
- work: what each rule of the spec does to this input, one short step at a time, up to the result
- gives: the exact value it returns, as a Python literal, with quotes around text: 'ab' not ab.
  {types}. Leave it empty if it raises
- raises: the exception it raises, or "" if it returns
Cover every rule, and what a careless programmer gets wrong: empty input, one item, the values
right at and next to each limit, ties, repeats, and rules that meet in one input. Keep inputs
short enough to work out the result by hand. Only test what the spec says: where it says nothing,
leave it out."""


@dataclass(frozen=True)
class Case:
    call: str
    gives: str  # a Python literal, or "" when it raises
    raises: str = ""
    rule: str = ""


def functions(spec: str) -> dict[str, ast.expr | None]:
    """The functions a spec defines, by its `def` lines, and what each returns."""
    out: dict[str, ast.expr | None] = {}
    for line in spec.splitlines():
        if line.strip().startswith("def "):
            with contextlib.suppress(SyntaxError):
                node = ast.parse(line.strip().rstrip(":") + ": ...").body[0]
                if isinstance(node, ast.FunctionDef):
                    out[node.name] = node.returns
    return out


NOT_A_LITERAL = (SyntaxError, ValueError, TypeError, MemoryError, RecursionError)
SIMPLE = {"int": int, "str": str, "bool": bool}


def literal(said: str, returns: ast.expr | None) -> str:
    """What was meant, as a literal of the type a function returns. ValueError if it isn't one."""
    said = said.strip()
    if isinstance(returns, ast.Name) and returns.id == "str":
        try:
            value = ast.literal_eval(said)
        except NOT_A_LITERAL:
            value = said
        return repr(value if isinstance(value, str) else said)  # quotes are often left out
    try:
        return repr(_of_type(ast.literal_eval(said), returns))
    except NOT_A_LITERAL as e:
        raise ValueError(f"not what it returns: {said}") from e


def _of_type(value: Any, kind: ast.expr | None) -> Any:
    """`value`, if it fits the annotation. A list where a tuple belongs becomes one."""
    if isinstance(kind, ast.Name) and kind.id in SIMPLE:
        if type(value) is not SIMPLE[kind.id]:
            raise ValueError(value)
    elif isinstance(kind, ast.Subscript) and isinstance(kind.value, ast.Name):
        inside = kind.slice.elts if isinstance(kind.slice, ast.Tuple) else [kind.slice]
        if kind.value.id == "list" and isinstance(value, list):
            return [_of_type(v, inside[0]) for v in value]
        if kind.value.id == "dict" and isinstance(value, dict):
            return {_of_type(k, inside[0]): _of_type(v, inside[1]) for k, v in value.items()}
        if kind.value.id == "tuple" and isinstance(value, list | tuple):
            if isinstance(inside[-1], ast.Constant):  # tuple[int, ...]
                return tuple(_of_type(v, inside[0]) for v in value)
            return tuple(_of_type(v, k) for v, k in zip(value, inside, strict=True))
        if kind.value.id in ("list", "dict", "tuple"):
            raise ValueError(value)
    return value  # float, X | None and the like: whatever it is


def read(said: dict[str, str], module: str, spec: str) -> Case:
    """A case as filled in. ValueError says why it can't be used."""
    call = said["call"].strip().replace(f"{module}.", "")
    if problems := check_code(call):
        raise ValueError("; ".join(problems))
    try:
        node = ast.parse(call, mode="eval").body
    except SyntaxError as e:
        raise ValueError("not an expression") from e
    known = functions(spec)
    used = {
        n.func.id
        for n in ast.walk(node)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    if not used & set(known):
        raise ValueError("doesn't call the module")
    if raises := said["raises"]:
        # "the input never contains digits" is read as an error by every model we have
        if raises not in spec:
            raise ValueError("the spec names no such error")
        return Case(call, "", raises, said["rule"])
    outer = node.func.id if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) else ""
    return Case(call, literal(said["gives"], known.get(outer)), "", said["rule"])


def write(desk: Desk, module: str, spec: str, max_tokens: int = 5000) -> list[Case]:
    case = form(
        {
            "rule": text(200),
            "call": text(300),
            "work": text(300),  # without it the result was guessed
            "gives": text(400),
            "raises": {"type": "string", "enum": ["", *ERRORS]},
        }
    )
    returns = {f: ast.unparse(r) for f, r in functions(spec).items() if r}
    types = "; ".join(f"{f} returns {r}" for f, r in returns.items()) or "Mind its type"
    prompt = _WRITE.format(module=module, spec=spec, most=MOST_CASES, types=types)
    said = desk.ask("tester", prompt, form({"cases": listed(case, 4, MOST_CASES)}), max_tokens)
    out: dict[str, Case] = {}
    for c in (said or {}).get("cases", []):
        with contextlib.suppress(ValueError):
            one = read(c, module, spec)
            out.setdefault(one.call, one)
    return list(out.values())


def render(module: str, cases: list[Case]) -> str:
    """The cases as pytest, one test each, numbered from 0."""
    lines = ["import pytest", f"from {module} import *", ""]
    for i, c in enumerate(cases):
        lines += ["", f"def test_case_{i}():"]
        if c.raises:
            lines += [f"    with pytest.raises({c.raises}):", f"        {c.call}", ""]
        else:
            lines += [f"    assert ({c.call}) == {c.gives}", ""]
    return "\n".join(lines)


def disproved(versions: list[tuple[str, str]], cases: list[Case]) -> list[Case]:
    """The cases two versions by different models fail with the same result. `versions` are
    (model, code). An error in both proves nothing: forgetting the empty list is easy to do
    twice."""
    seen = [(model, results(code, cases)) for model, code in versions]
    out = []
    for i, c in enumerate(cases):
        got = {(r[i], model) for model, r in seen if r and r[i] not in CRASHED}
        wrong = [result for result, _ in got if c.raises or not _same(result, c.gives)]
        if any(wrong.count(result) > 1 for result in wrong):
            out.append(c)
    return out


def _same(result: str, gives: str) -> bool:
    try:
        return bool(ast.literal_eval(result) == ast.literal_eval(gives))
    except NOT_A_LITERAL:
        return False


def results(code: str, cases: list[Case]) -> list[str]:
    """What each call gives or raises. Empty if the code can't run."""
    lines = [code, "import json as _json", "_out = []"]
    for c in cases:
        lines += ["try:", f"    _out.append(repr({c.call}))"]
        lines += [f"except {e}:\n    _out.append('{e}')" for e in ERRORS]
        lines += ["except Exception:", f"    _out.append('{CRASHED[-1]}')"]
    ran = run_python(Role.TESTER, "\n".join([*lines, "print(_json.dumps(_out))"]))
    try:
        return [str(r) for r in json.loads(ran.output)] if ran.ok else []
    except ValueError:
        return []
