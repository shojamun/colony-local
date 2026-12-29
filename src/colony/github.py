"""Colony's own copy of its repo, and its pull requests. Every command goes through `policy`.

The copy lives in Colony's home, so the user's checkout is never touched. Branches are named
`colony/...`; nothing else is ever pushed. A merge names the commit that was tested.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from colony.policy import PolicyViolation, check_command
from colony.schemas import Role

ROLE = Role.EFFICIENCY
PREFIX = "colony/"
TIMEOUT_S = 180.0

Checks = Literal["running", "passed", "failed"]


class GitError(RuntimeError):
    """git or GitHub said no, or can't be reached."""


@dataclass(frozen=True)
class PullRequest:
    number: int
    state: Literal["OPEN", "MERGED", "CLOSED"]
    checks: Checks
    failed_run: str = ""  # the test run to read
    outdated: bool = False  # it no longer fits the code it was made from
    commit: str = ""  # its newest one


def _env(folder: Path) -> dict[str, str]:
    """Whose name is on the commits, and the push guard, without writing any git settings."""
    settings = {
        "user.name": "Colony",
        "user.email": "colony@localhost",
        "core.hooksPath": (folder / ".githooks").as_posix(),
        "core.safecrlf": "false",
        "core.longpaths": "true",  # Windows stops at 260 letters otherwise
    }
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"}
    env["GIT_CONFIG_COUNT"] = str(len(settings))
    for i, (k, v) in enumerate(settings.items()):
        env |= {f"GIT_CONFIG_KEY_{i}": k, f"GIT_CONFIG_VALUE_{i}": v}
    return env


def run(cwd: Path, *argv: str) -> str:
    check_command(ROLE, list(argv))
    exe = shutil.which(argv[0])
    if exe is None:
        raise GitError(f"{argv[0]} isn't installed")
    try:
        done = subprocess.run(
            [exe, *argv[1:]], cwd=cwd, env=_env(cwd), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=TIMEOUT_S,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        raise GitError(f"{argv[0]} {argv[1]} took too long") from None
    if done.returncode:
        raise GitError(f"{argv[0]} {argv[1]}: {(done.stderr or done.stdout).strip()[-400:]}")
    return done.stdout.strip()


def checks(rollup: list[dict[str, str]]) -> tuple[Checks, str]:
    """What the tests say, and the run to read when they failed. No tests yet is `running`."""
    bad = [c for c in rollup if c.get("conclusion") not in ("SUCCESS", "SKIPPED", "NEUTRAL", "")]
    if bad and all(c.get("status") == "COMPLETED" for c in rollup):
        m = re.search(r"/runs/(\d+)", bad[0].get("detailsUrl", ""))
        return "failed", m[1] if m else ""
    done = rollup and all(c.get("conclusion") for c in rollup)
    return ("passed" if done and not bad else "running"), ""


def what_failed(log: str) -> str:
    """The lines of a test log that say what went wrong, without its time stamps and colours."""
    lines = [re.sub(r"\x1b\[[0-9;]*m", "", ln.split("\t")[-1]) for ln in log.splitlines()]
    lines = [re.sub(r"^\ufeff?\d{4}-\S+Z ", "", ln) for ln in lines]
    told = [ln for ln in lines if re.match(r"E  |FAILED |ERROR |.*: error: |Would reformat", ln)]
    return "\n".join(dict.fromkeys(told))[:1500] or "\n".join(lines[-15:])[-1500:]


def names(failed: str) -> str:
    """Which tests failed, to tell whether two changes failed the same way."""
    return " ".join(sorted(set(re.findall(r"^FAILED (\S+)", failed, re.M))))


@dataclass
class GitHub:
    folder: Path  # Colony's copy
    checkout: Path  # where the running code comes from

    def base(self) -> str:
        """The branch the running code is on: changes are made to that, not to older code."""
        name = run(self.checkout, "git", "rev-parse", "--abbrev-ref", "HEAD")
        if name == "HEAD":
            raise GitError("the running code isn't on a branch")
        return name

    def fresh(self, branch: str, base: str) -> None:
        """The copy as `base` is on GitHub now, on a new branch."""
        if not (self.folder / ".git").exists():
            self.folder.mkdir(parents=True, exist_ok=True)
            run(self.folder, "git", "init", "-q")
        self._get(base)
        run(self.folder, "git", "checkout", "-q", "-f", "-B", branch, "FETCH_HEAD")

    def again(self, branch: str) -> None:
        """The copy as the branch was left, to add to it."""
        self._get(branch)
        run(self.folder, "git", "checkout", "-q", "-f", "-B", branch, "FETCH_HEAD")

    def _get(self, branch: str) -> None:
        url = run(self.checkout, "git", "remote", "get-url", "origin")
        run(self.folder, "git", "fetch", "-q", "--depth", "1", url, branch)

    def diff(self) -> str:
        return run(self.folder, "git", "diff", "--no-color")

    def push(self, branch: str, title: str) -> str:
        """The commit that is on GitHub now."""
        if not branch.startswith(PREFIX):
            raise PolicyViolation(f"Colony only pushes its own branches, not {branch}")
        url = run(self.checkout, "git", "remote", "get-url", "origin")
        run(self.folder, "git", "add", "-u", "src/colony")
        run(self.folder, "git", "commit", "-q", "-m", title)
        run(self.folder, "git", "push", "-q", url, f"{branch}:refs/heads/{branch}")
        return run(self.folder, "git", "rev-parse", "HEAD")

    def open(self, branch: str, base: str, title: str, body: str) -> str:
        """The address of the new pull request."""
        said = run(
            self.checkout, "gh", "pr", "create", "--draft", "--head", branch, "--base", base,
            "--title", title, "--body", body,
        )  # fmt: skip
        return said.splitlines()[-1]

    def look(self, number: int) -> PullRequest:
        fields = "state,mergeable,statusCheckRollup,headRefOid"
        said = json.loads(run(self.checkout, "gh", "pr", "view", str(number), "--json", fields))
        state, failed = checks(said["statusCheckRollup"])
        outdated = said["mergeable"] == "CONFLICTING"
        return PullRequest(number, said["state"], state, failed, outdated, said["headRefOid"])

    def why(self, pr: PullRequest) -> str:
        if not pr.failed_run:
            return "the tests failed"
        return what_failed(run(self.checkout, "gh", "run", "view", pr.failed_run, "--log-failed"))

    def rerun(self, failed_run: str) -> None:
        run(self.checkout, "gh", "run", "rerun", failed_run, "--failed")

    def ready(self, number: int) -> None:
        run(self.checkout, "gh", "pr", "ready", str(number))

    def merge(self, number: int, commit: str) -> None:
        """GitHub refuses if anything was added to it since."""
        run(
            self.checkout, "gh", "pr", "merge", str(number), "--merge",
            "--match-head-commit", commit,
        )  # fmt: skip

    def close(self, number: int, why: str) -> None:
        run(self.checkout, "gh", "pr", "close", str(number), "--comment", why)
