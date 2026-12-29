"""Run model-written code as safely as we can without containers.

Two layers, both required:

1. `check_code` statically rejects anything beyond pure computation: imports outside a short
   allowlist, file/eval/exec builtins, and dunder access (the usual escape hatches).
2. `run_pytest` runs tests in a subprocess with a timeout, a scrubbed environment (no tokens or
   credentials inherited), isolated mode (`-I`), and the workspace as its own pytest root.

After the tests, `autofix` and `lint` hold agent code to the repo's own standard (ruff and
strict mypy), so what agents write can be adopted without a cleanup pass.

`run_python` is the tool every agent has for its own scripts: a process of its own that the
operating system also holds back (`jail.py`).

Tests run without that jail, since pytest needs files. Before agents write code that needs files,
network or subprocesses, workers move into containers (see docs/WORKFLOW.md).
"""

from __future__ import annotations

import ast
import functools
import importlib
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from colony.policy import Action, check_action, check_command
from colony.schemas import Role

ALLOWED_IMPORTS = frozenset(
    {
        "math",
        "re",
        "itertools",
        "collections",
        "functools",
        "dataclasses",
        "typing",
        "string",
        "json",
        "heapq",
        "bisect",
        "statistics",
        "datetime",
        "decimal",
        "fractions",
        "enum",
        "operator",
        "__future__",
    }
)
TOOL_IMPORTS = ALLOWED_IMPORTS | {"random", "textwrap", "difflib", "colorsys", "time"}
BANNED_CALLS = frozenset(
    {
        "open",
        "eval",
        "exec",
        "compile",
        "__import__",
        "input",
        "breakpoint",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
        "memoryview",
    }
)
# Ways to reach code or frames by name instead of by attribute.
_BANNED_ATTRS = frozenset(
    {"attrgetter", "methodcaller", "get_type_hints", "ForwardRef", "evaluate_forward_ref"}
    | {"gi_frame", "gi_code", "cr_frame", "cr_code", "ag_frame", "ag_code", "tb_frame", "tb_next"}
    | {"f_globals", "f_locals", "f_builtins", "f_back", "f_code"}
)
_ALLOWED_DUNDER_NAMES = frozenset({"__name__", "__init__", "__repr__", "__eq__", "__lt__"})
ENV_KEEP = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")


@functools.cache
def _borrowed(imports: frozenset[str]) -> frozenset[str]:
    """Modules that allowed ones carry along: `dataclasses.sys.modules["os"]` is the whole PC."""
    names = set()
    for m in imports | {"copy"}:
        for k, v in vars(importlib.import_module(m)).items():
            if isinstance(v, types.ModuleType) and v.__name__.split(".")[0] not in imports:
                names.add(k)
    return frozenset(names - {"copy"})  # list.copy; what `copy` carries is in the list


def _reach(name: str, imports: frozenset[str]) -> str | None:
    """Why this attribute or imported name is refused, if it is."""
    if name.startswith("__"):
        return f"dunder attribute not allowed: .{name}"
    if name in _BANNED_ATTRS or name in _borrowed(imports):
        return f"attribute not allowed: .{name}"
    return None


def check_code(source: str, imports: frozenset[str] = ALLOWED_IMPORTS) -> list[str]:
    """Return the reasons `source` may not run. Empty means it passed."""
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return [f"syntax error: {e.msg} (line {e.lineno})"]
    problems: list[str] = []
    for node in ast.walk(tree):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                problems.append("relative imports are not allowed")
            modules = [node.module or ""]
            if node.module != "__future__":
                problems += filter(None, (_reach(a.name, imports) for a in node.names))
        for m in modules:
            if m.split(".")[0] not in imports:
                problems.append(f"import not allowed: {m}")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "input"
        ):
            problems.append("call not allowed: input()")
        # by any mention: `f = eval` needs no call. A variable may still be named `input`.
        if isinstance(node, ast.Name) and node.id in BANNED_CALLS - {"input"}:
            problems.append(f"call not allowed: {node.id}()")
        if isinstance(node, ast.Attribute) and (why := _reach(node.attr, imports)):
            problems.append(why)
        if isinstance(node, ast.MatchClass):  # `case object(__class__=c)` reads attributes too
            problems += filter(None, (_reach(a, imports) for a in node.kwd_attrs))
        if (
            isinstance(node, ast.Name)
            and node.id.startswith("__")
            and node.id not in _ALLOWED_DUNDER_NAMES
        ):
            problems.append(f"dunder name not allowed: {node.id}")
    return sorted(set(problems))


@dataclass(frozen=True)
class Ran:
    ok: bool
    output: str  # what it printed, or why it didn't run


def run_python(
    role: Role, source: str, names: dict[str, Any] | None = None, timeout_s: float = 10.0
) -> Ran:
    """Any agent's script, with `names` as its variables. It can compute and print; the rest of
    the PC is out of reach (see `jail.py`)."""
    check_action(role, Action.RUN_SCRIPT)
    if problems := check_code(source, TOOL_IMPORTS):
        return Ran(False, "refused: " + "; ".join(problems))
    asked = {"source": source, "names": names or {}, "modules": sorted(TOOL_IMPORTS)}
    # the real interpreter: a venv's is a launcher that starts a second process
    python = getattr(sys, "_base_executable", None) or sys.executable
    argv = [python, "-I", "-S", "-B", str(Path(__file__).with_name("jail.py"))]
    env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    try:
        proc = subprocess.run(
            argv,
            input=json.dumps(asked, default=str).encode(),
            cwd=tempfile.gettempdir(),
            env=env,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return Ran(False, f"stopped after {timeout_s:.0f}s: do less work")
    try:
        said = json.loads(proc.stdout)
        return Ran(bool(said["ok"]), str(said["output"]))
    except (ValueError, KeyError, TypeError):  # killed, out of memory, or it couldn't be confined
        return Ran(False, f"it crashed: {proc.stderr.decode(errors='replace')[-300:].strip()}")


@dataclass(frozen=True)
class TestRun:
    __test__ = False  # not a pytest test class

    passed: int
    failed: int
    errors: int
    timed_out: bool
    output: str  # tail of pytest output, for feedback
    exit_code: int = -1

    @property
    def ok(self) -> bool:
        clean = self.failed == 0 and self.errors == 0 and not self.timed_out
        return self.exit_code == 0 and self.passed > 0 and clean


def _summary(stdout: str) -> str:
    """pytest's last line, e.g. "1 failed, 22 passed in 0.12s". Counts come only from here:
    test output can quote anything, including "0 failed"."""
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def _count(pattern: str, text: str) -> int:
    m = re.search(rf"(\d+) {pattern}\b", text)
    return int(m.group(1)) if m else 0


def run_pytest(workspace: Path, timeout_s: float = 60.0, tail_chars: int = 3000) -> TestRun:
    (workspace / "pytest.ini").write_text(
        "[pytest]\n", encoding="utf-8"
    )  # own root, no repo config
    # -B: never write .pyc. Its cache key is mtime (1 s resolution) + size, so a same-size fix
    # written within a second of a failing run would otherwise be tested as the old code.
    argv = [
        sys.executable,
        "-I",
        "-B",
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "--no-header",
    ]
    check_command(Role.TESTER, argv)
    env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    try:
        proc = subprocess.run(
            argv,
            cwd=workspace,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return TestRun(0, 0, 0, True, f"tests timed out after {timeout_s:.0f}s")
    out = (proc.stdout + proc.stderr)[-tail_chars:]
    summary = _summary(proc.stdout)
    return TestRun(
        passed=_count("passed", summary),
        failed=_count("failed", summary),
        errors=_count("errors?", summary),
        timed_out=False,
        output=out,
        exit_code=proc.returncode,
    )


# --- lint: the repo's ruff rules and strict mypy, applied to the agent's module ---------------

# Mirrors [tool.ruff] in pyproject.toml (a test keeps them equal). Passed on the command line
# with --isolated so no config file anywhere near the workspace can change the rules.
RUFF_ARGS = ["--line-length", "100", "--target-version", "py312"]
RUFF_SELECT = "E,F,I,UP,B,SIM,RUF"
_RUFF = ["ruff", "check", "--isolated", "--no-cache", *RUFF_ARGS, "--select", RUFF_SELECT]
# The mypy cache makes a check 0.4 s instead of 3.5 s (stdlib stubs). But mypy trusts a cached
# module whose whole-second mtime and size are unchanged, so a same-size rewrite within one
# second would be checked as the old file. So: one cache dir per process, and before each check
# the module gets an mtime from a counter that only goes up. No stamp repeats in that cache, so
# mypy always compares content hashes for the module, while the stdlib stays cached.
MYPY_CACHE_ROOT = Path(tempfile.gettempdir()) / "colony-mypy-cache"
_MYPY_FLAGS = [
    "--no-error-summary",
    "--hide-error-context",
    "--no-color-output",
    "--disable-error-code=type-arg",  # art jobs are told to write `def art() -> dict:`
]
_stamps = itertools.count(int(time.time()))
_stamp_lock = threading.Lock()


def drop_old(folder: Path, age_s: float) -> None:
    """Removes the folders in it that nothing was added to for so long."""
    if not folder.is_dir():
        return
    cutoff = time.time() - age_s
    for d in folder.iterdir():
        if d.is_dir() and not d.is_symlink() and d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)


def _mypy_cache() -> Path:
    """This process's cache dir. Dirs of other processes untouched for a day are removed."""
    mine = MYPY_CACHE_ROOT / str(os.getpid())
    if not mine.exists():
        mine.mkdir(parents=True)
        drop_old(MYPY_CACHE_ROOT, 86400)
    return mine


@dataclass(frozen=True)
class LintRun:
    issues: list[str]  # "m.py:3:5: E741 ..." / "m.py:1: error: ...", workspace paths removed

    @property
    def ok(self) -> bool:
        return not self.issues


def _tool(workspace: Path, args: list[str], timeout_s: float) -> str:
    argv = [sys.executable, "-I", "-B", "-m", *args]
    check_command(Role.TESTER, argv)
    env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    try:
        proc = subprocess.run(
            argv, cwd=workspace, env=env, capture_output=True, text=True,
            timeout=timeout_s, check=False,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return f"{args[0]} timed out after {timeout_s:.0f}s"
    return proc.stdout + proc.stderr


def autofix(workspace: Path, module: str, timeout_s: float = 60.0) -> bool:
    """Apply ruff's safe fixes and formatting. True if the file changed.

    A fix that would no longer pass `check_code` is undone, so the sandbox gate still holds.
    """
    path = workspace / f"{module}.py"
    before = path.read_text(encoding="utf-8")
    _tool(workspace, [*_RUFF, "--fix", "--quiet", path.name], timeout_s)
    fmt = ["ruff", "format", "--isolated", "--no-cache", *RUFF_ARGS, "--quiet", path.name]
    _tool(workspace, fmt, timeout_s)
    after = path.read_text(encoding="utf-8")
    if after != before and check_code(after):
        path.write_text(before, encoding="utf-8")
        return False
    return after != before


def lint(workspace: Path, module: str, timeout_s: float = 60.0) -> LintRun:
    """What ruff can't fix, plus strict mypy errors, one line per issue."""
    name = f"{module}.py"
    with _stamp_lock:
        stamp = next(_stamps)
    os.utime(workspace / name, (stamp, stamp))
    out = _tool(workspace, [*_RUFF, "--output-format", "concise", name], timeout_s)
    mypy = ["mypy", "--strict", "--cache-dir", str(_mypy_cache()), *_MYPY_FLAGS, name]
    out += _tool(workspace, [*mypy, "--show-error-codes"], timeout_s)
    issues = []
    for raw in out.splitlines():
        line = raw.strip().replace("\\", "/")
        if "timed out" in line:
            issues.append(line)
            continue
        at = line.find(name + ":")
        if at != -1 and ": note:" not in line:
            issues.append(line[at:])
    return LintRun(issues)
