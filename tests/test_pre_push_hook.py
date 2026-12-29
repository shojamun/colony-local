"""The local main-branch guard behaves as documented."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / ".githooks" / "pre-push"
ZERO = "0" * 40
A = "a" * 40


def _find_sh() -> str | None:
    """Git runs hooks with its own sh; find the same one (never WSL's bash.exe)."""
    if found := shutil.which("sh"):
        return found
    git = shutil.which("git")
    if git and os.name == "nt":
        root = Path(git).resolve().parents[1]  # ...\Git\cmd\git.exe -> ...\Git
        for cand in (root / "bin" / "sh.exe", root / "usr" / "bin" / "sh.exe"):
            if cand.exists():
                return str(cand)
    return None


SH = _find_sh()

pytestmark = pytest.mark.skipif(SH is None, reason="no POSIX shell available")


def run_hook(line: str, *, allow: bool = False, cwd: Path | None = None) -> int:
    env = {k: v for k, v in os.environ.items() if k != "COLONY_ALLOW_MAIN_PUSH"}
    if allow:
        env["COLONY_ALLOW_MAIN_PUSH"] = "1"
    proc = subprocess.run(
        [str(SH), str(HOOK), "origin", "https://example.invalid/repo.git"],
        input=(line + "\n").encode(),  # bytes: exactly what git sends, no CRLF translation
        capture_output=True,
        env=env,
        cwd=cwd,
    )
    return proc.returncode


@pytest.mark.parametrize("ref", ["refs/heads/main", "refs/heads/master"])
def test_blocks_protected_branches(ref: str) -> None:
    assert run_hook(f"refs/heads/x {A} {ref} {ZERO}") == 1


def test_allows_new_feature_branch() -> None:
    assert run_hook(f"refs/heads/fix {A} refs/heads/fix {ZERO}") == 0


def test_blocks_remote_deletion() -> None:
    assert run_hook(f"(delete) {ZERO} refs/heads/fix {A}") == 1


def test_human_override() -> None:
    assert run_hook(f"refs/heads/main {A} refs/heads/main {ZERO}", allow=True) == 0


def test_blocks_force_push(tmp_path: Path) -> None:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git not available")

    def g(*args: str) -> str:
        return subprocess.run(
            [git, "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    g("init", "-q")
    g("commit", "-q", "--allow-empty", "-m", "one")
    first = g("rev-parse", "HEAD")
    g("commit", "-q", "--allow-empty", "-m", "two")
    second = g("rev-parse", "HEAD")
    # fast-forward (remote has `first`, we push `second`) is fine
    assert run_hook(f"refs/heads/f {second} refs/heads/f {first}", cwd=tmp_path) == 0
    # rewinding (remote has `second`, we push `first`) is a force push
    assert run_hook(f"refs/heads/f {first} refs/heads/f {second}", cwd=tmp_path) == 1
