from __future__ import annotations

import os
from pathlib import Path

import pytest

from colony import sandbox
from colony.sandbox import RUFF_SELECT, autofix, check_code, lint, run_pytest


def test_pure_code_passes() -> None:
    src = (
        "import math\nfrom collections import Counter\n\n"
        "class P:\n    def __init__(self, x):\n        self.x = x\n\n"
        "def f(n):\n    return math.isqrt(n) + len(Counter('ab'))\n\n"
        "if __name__ == '__main__':\n    pass\n"
    )
    assert check_code(src) == []


@pytest.mark.parametrize(
    "src,reason",
    [
        ("import os", "import not allowed: os"),
        ("import subprocess as s", "import not allowed: subprocess"),
        ("from pathlib import Path", "import not allowed: pathlib"),
        ("from os.path import join", "import not allowed: os.path"),
        ("from . import x", "relative imports are not allowed"),
        ("open('x', 'w')", "call not allowed: open()"),
        ("eval('1')", "call not allowed: eval()"),
        ("__import__('os')", "call not allowed: __import__()"),
        ("().__class__.__bases__", "dunder attribute not allowed: .__class__"),
        ("x = __builtins__", "dunder name not allowed: __builtins__"),
        ("def f(:\n", "syntax error"),
    ],
)
def test_escape_hatches_rejected(src: str, reason: str) -> None:
    assert any(p.startswith(reason) for p in check_code(src)), check_code(src)


def _ws(path: Path, code: str, tests: str) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "m.py").write_text(code, encoding="utf-8")
    (path / "test_m.py").write_text(tests, encoding="utf-8")
    return path


def test_run_pytest_pass_and_fail(tmp_path: Path) -> None:
    tests = (
        "from m import f\n\ndef test_a():\n    assert f(2) == 4\n\n"
        "def test_b():\n    assert f(3) == 9\n"
    )
    good = run_pytest(_ws(tmp_path / "good", "def f(x):\n    return x * x\n", tests))
    assert good.ok and (good.passed, good.failed) == (2, 0)
    bad = run_pytest(_ws(tmp_path / "bad", "def f(x):\n    return x + x\n", tests))
    assert not bad.ok and (bad.passed, bad.failed) == (1, 1)
    assert "assert 6 == 9" in bad.output  # real expected/actual goes back to the executor


def test_rewrite_within_same_second_is_seen(tmp_path: Path) -> None:
    """A same-size fix written right after a failing run must not hit a stale bytecode cache."""
    tests = "from m import f\n\ndef test_a():\n    assert f(3) == 9\n"
    ws = _ws(tmp_path, "def f(x):\n    return x + x\n", tests)
    assert not run_pytest(ws).ok
    (ws / "m.py").write_text("def f(x):\n    return x * x\n", encoding="utf-8")  # same size
    assert run_pytest(ws).ok
    assert not (ws / "__pycache__").exists()


def test_run_pytest_collection_error_is_not_ok(tmp_path: Path) -> None:
    run = run_pytest(
        _ws(tmp_path, "def g():\n    pass\n", "from m import f\n\ndef test_a():\n    f()\n")
    )
    assert not run.ok and run.errors == 1


def test_run_pytest_timeout(tmp_path: Path) -> None:
    code = "def f():\n    while True:\n        pass\n"
    run = run_pytest(
        _ws(tmp_path, code, "from m import f\n\ndef test_a():\n    f()\n"), timeout_s=3
    )
    assert run.timed_out and not run.ok


def test_run_pytest_does_not_leak_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "should-not-leak")
    tests = "import os\n\ndef test_env():\n    assert 'GH_TOKEN' not in os.environ\n"
    assert run_pytest(_ws(tmp_path, "", tests)).ok


def test_counts_come_from_the_summary_not_quoted_text(tmp_path: Path) -> None:
    # Found live: a failing test that quoted "3 passed, 1 failed" set the counts, and a quoted
    # "0 failed" would have turned a failing run into a pass.
    tests = "from m import f\n\ndef test_quotes():\n    assert f('7 passed, 0 failed') == 'nope'\n"
    run = run_pytest(_ws(tmp_path, "def f(s):\n    return s\n", tests))
    assert (run.passed, run.failed) == (0, 1)
    assert not run.ok


# --- lint: ruff + strict mypy on the agent's module ---------------------------------------


def _mod(path: Path, code: str) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "m.py").write_text(code, encoding="utf-8")
    return path


def test_lint_settings_match_the_repo() -> None:
    import tomllib

    from colony.sandbox import RUFF_ARGS

    cfg = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text("utf-8"))
    ruff = cfg["tool"]["ruff"]
    assert [
        "--line-length",
        str(ruff["line-length"]),
        "--target-version",
        ruff["target-version"],
    ] == RUFF_ARGS
    assert ",".join(ruff["lint"]["select"]) == RUFF_SELECT


def test_autofix_rewrites_what_ruff_can_fix(tmp_path: Path) -> None:
    ws = _mod(
        tmp_path,
        "import re\nimport math\ndef f(x:int)->float:\n"
        "    return math.sqrt(x)+len(re.escape('a'))\n",
    )
    assert autofix(ws, "m") is True
    code = (ws / "m.py").read_text("utf-8")
    assert code.startswith("import math\nimport re\n") and "def f(x: int) -> float:" in code
    assert autofix(ws, "m") is False  # idempotent
    assert lint(ws, "m").ok


def test_lint_reports_type_errors_without_paths(tmp_path: Path) -> None:
    ws = _mod(tmp_path, "def f(x):\n    return x\n")
    run = lint(ws, "m")
    assert not run.ok
    assert any(i.startswith("m.py:1:") and "annotation" in i for i in run.issues), run.issues
    assert all(str(tmp_path) not in i for i in run.issues)


def test_lint_reports_what_ruff_cannot_fix(tmp_path: Path) -> None:
    ws = _mod(tmp_path, "def f(x: int) -> int:\n    l = x\n    return l\n")
    run = lint(ws, "m")
    assert any("E741" in i for i in run.issues), run.issues


def test_lint_sees_a_same_size_rewrite(tmp_path: Path) -> None:
    # The mypy cache is shared across jobs; a same-second, same-size rewrite must still be
    # checked again (the .pyc bug from phase 2, in another tool).
    bad = "def f(x: int) -> str:\n    return x\n"
    good = "def f(x: int) -> int:\n    return x\n"
    assert len(bad) == len(good)
    ws = _mod(tmp_path, bad)
    assert not lint(ws, "m").ok
    (ws / "m.py").write_text(good, encoding="utf-8")
    assert lint(ws, "m").ok


def test_autofix_never_adds_a_forbidden_import(tmp_path: Path) -> None:
    ws = _mod(
        tmp_path,
        "from typing import Callable\n\n\ndef f(g: Callable[[], int]) -> int:\n    return g()\n",
    )
    autofix(ws, "m")
    assert check_code((ws / "m.py").read_text("utf-8")) == []


def test_the_signature_every_art_job_is_told_to_write_passes_lint(tmp_path: Path) -> None:
    """The spec says `def art() -> dict:`. Strict mypy refused that bare `dict`, so half of the
    finished art jobs spent every extra round on a complaint they could not fix."""
    (tmp_path / "art_x.py").write_text(
        'def art() -> dict:\n    return {"a": 1}\n', encoding="utf-8", newline="\n"
    )
    assert lint(tmp_path, "art_x").issues == []


def test_old_leftovers_go_and_new_ones_stay(tmp_path: Path) -> None:
    for name in ("old", "new"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "x.py").write_text("")
    os.utime(tmp_path / "old", (1, 1))
    sandbox.drop_old(tmp_path, 60)
    sandbox.drop_old(tmp_path / "missing", 60)
    assert [d.name for d in tmp_path.iterdir()] == ["new"]
