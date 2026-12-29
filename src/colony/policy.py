"""Ground rules, enforced in code. Every tool call an agent makes goes through these checks.

These are the first line of defence, not the only one: argv checks can't stop `python`
from doing anything Python can do. The real boundary is the container each worker runs
in (only its workspace mounted, no credentials, network only through the fetch proxy).
Defence in depth: policy here + sandbox there + PR gate + audit log.

Rules:
1. Only system-tier roles (log reviewer, efficiency) may change system code, and only on a
   branch. Pushing to main, force-pushing and deleting branches are always refused.
2. No purchases, no accounts, no credentials: agents get no payment details and no browser
   (the UI inspector opens one page only, Colony's own dashboard on this PC). Web access is
   GET/HEAD only, https only, to allow-listed domains (the list below, and what the user
   adds with `colony sites`).
3. File access stays inside the agent's workspace (symlinks and `..` are resolved first).
4. Commands come from a short allowlist and run without a shell. Dependency changes are
   system-tier only, because they go through a reviewed PR.
5. On GitHub, the system tier may open, read, finish and close pull requests. It may merge one
   only as the exact commit that was tested, and never past the checks (`builder` allows it for
   changes that only move code; the user merges the rest).
6. Every agent may run its own Python scripts, in a jail without files, web or other programs.
"""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path, PurePath
from urllib.parse import urlsplit

from colony.schemas import Role


class Action(StrEnum):
    READ_WORKSPACE = "read_workspace"
    WRITE_WORKSPACE = "write_workspace"
    RUN_COMMAND = "run_command"
    WEB_FETCH = "web_fetch"
    ASSIGN_TASKS = "assign_tasks"
    ANSWER_QUESTIONS = "answer_questions"
    CALL_CLAUDE = "call_claude"
    WRITE_SYSTEM_CODE = "write_system_code"
    OPEN_SYSTEM_PR = "open_system_pr"
    INSPECT_UI = "inspect_ui"
    RUN_SCRIPT = "run_script"  # compute in `sandbox.run_python`: no files, web or programs


_SYSTEM = frozenset(
    {
        Action.READ_WORKSPACE,
        Action.RUN_COMMAND,
        Action.CALL_CLAUDE,
        Action.WRITE_SYSTEM_CODE,
        Action.OPEN_SYSTEM_PR,
    }
)

_OWN: dict[Role, frozenset[Action]] = {
    Role.LOG_REVIEWER: _SYSTEM,
    Role.EFFICIENCY: _SYSTEM,
    Role.FRONT_DESK: frozenset({Action.ASSIGN_TASKS}),  # the teams have their own limits
    Role.MANAGER: frozenset(
        {Action.READ_WORKSPACE, Action.ASSIGN_TASKS, Action.ANSWER_QUESTIONS, Action.CALL_CLAUDE}
    ),
    Role.BEST_PRACTICE: frozenset({Action.READ_WORKSPACE, Action.WEB_FETCH}),
    # Writes go through check_path with the reports folder as its workspace.
    Role.REPORTER: frozenset({Action.READ_WORKSPACE, Action.WRITE_WORKSPACE}),
    Role.SQUAD_LEAD: frozenset({Action.READ_WORKSPACE}),  # reports through the message bus
    Role.ART_DIRECTOR: frozenset({Action.READ_WORKSPACE}),  # judges pictures, changes nothing
    Role.QUALITY: frozenset({Action.READ_WORKSPACE}),  # its checks run in the tester's sandbox
    # Writes only theme data (validated numbers and colours) in its own folder, never code.
    Role.UI_DESIGNER: frozenset({Action.READ_WORKSPACE, Action.WRITE_WORKSPACE}),
    Role.UI_INSPECTOR: frozenset({Action.INSPECT_UI}),
    # Finds, and never fixes: the system tier does that, in a pull request.
    Role.AUDITOR: frozenset({Action.READ_WORKSPACE, Action.INSPECT_UI}),
    Role.RESEARCHER: frozenset({Action.READ_WORKSPACE, Action.WRITE_WORKSPACE, Action.WEB_FETCH}),
    Role.EXECUTOR: frozenset({Action.READ_WORKSPACE, Action.WRITE_WORKSPACE, Action.RUN_COMMAND}),
    Role.TESTER: frozenset({Action.READ_WORKSPACE, Action.WRITE_WORKSPACE, Action.RUN_COMMAND}),
}

# Every agent may compute: a script in the jail can only print.
PERMISSIONS = {role: acts | {Action.RUN_SCRIPT} for role, acts in _OWN.items()}

SYSTEM_CODERS = frozenset(r for r, acts in PERMISSIONS.items() if Action.WRITE_SYSTEM_CODE in acts)

ALLOWED_PROGRAMS = frozenset({"python", "pytest", "ruff", "mypy", "git", "uv"})
_WORKER_GIT = frozenset(
    {"status", "diff", "add", "commit", "log", "show", "init", "rev-parse", "switch", "checkout"}
)
_SYSTEM_GIT = _WORKER_GIT | {"push", "fetch", "pull", "branch", "merge-base", "remote"}
_PROTECTED_REFS = frozenset({"main", "master", "head"})
_DANGEROUS_PUSH_FLAGS = frozenset(
    {"-f", "--force", "--force-with-lease", "--mirror", "--delete", "-d"}
)
_GITHUB = frozenset(
    {("pr", "create"), ("pr", "view"), ("pr", "ready"), ("pr", "close")}
    | {("run", "view"), ("run", "rerun")}
)
_WORKER_UV = frozenset({"run", "sync"})
_SYSTEM_UV = _WORKER_UV | {"lock", "add", "remove"}

DEFAULT_WEB_ALLOWLIST = frozenset(
    {
        "docs.python.org",
        "pypi.org",
        "github.com",
        "raw.githubusercontent.com",
        "developer.mozilla.org",
        "en.wikipedia.org",
        "stackoverflow.com",
        "peps.python.org",
    }
)


class PolicyViolation(Exception):
    """Raised when an agent tries something the ground rules forbid. Always logged."""


def allowed(role: Role, action: Action) -> bool:
    return action in PERMISSIONS[role]


def check_action(role: Role, action: Action) -> None:
    if not allowed(role, action):
        raise PolicyViolation(f"{role.value} may not {action.value}")


def check_path(role: Role, workspace: Path, target: str | Path, *, write: bool) -> Path:
    """Resolve `target` and refuse anything outside `workspace`."""
    check_action(role, Action.WRITE_WORKSPACE if write else Action.READ_WORKSPACE)
    ws = workspace.resolve()
    t = Path(target)
    resolved = (t if t.is_absolute() else ws / t).resolve()
    if not resolved.is_relative_to(ws):
        raise PolicyViolation(f"path escapes workspace: {target}")
    return resolved


def locked(script: Path) -> list[str]:
    """How node runs a script that may read itself and nothing else: no files, network, programs,
    or code made out of text."""
    lock = ["--permission", "--disallow-code-generation-from-strings"]
    return [*lock, f"--allow-fs-read={script}", str(script)]


def _program_name(arg0: str) -> str:
    name = PurePath(arg0.replace("\\", "/")).name.lower()
    return name.removesuffix(".exe")


def check_command(role: Role, argv: list[str]) -> None:
    """Validate an argv list (it will be run with shell=False)."""
    check_action(role, Action.RUN_COMMAND)
    if not argv:
        raise PolicyViolation("empty command")
    prog = _program_name(argv[0])
    if prog == "gh":
        check_action(role, Action.OPEN_SYSTEM_PR)
        if argv[1:3] == ["pr", "merge"]:
            _check_merge(argv[3:])
            return
        if tuple(argv[1:3]) not in _GITHUB or {"--delete-branch", "-d"} & set(argv):
            raise PolicyViolation(f"not allowed on GitHub: {' '.join(argv[1:3])}")
        return
    if prog == "node":  # reads the page's code, or runs it locked in: see `playtest`
        check_action(role, Action.WRITE_SYSTEM_CODE)
        if argv[1:] == locked(Path(__file__).with_name("playtest.js")):
            return
        if len(argv) != 3 or argv[1] != "--check" or not re.fullmatch(r"\w[\w/.]*\.js", argv[2]):
            raise PolicyViolation("node may only check a script: node --check <file>")
        return
    if prog not in ALLOWED_PROGRAMS:
        raise PolicyViolation(f"program not allowed: {prog}")
    is_system = role in SYSTEM_CODERS
    sub = argv[1].lower() if len(argv) > 1 else ""

    if prog == "git":
        allowed_subs = _SYSTEM_GIT if is_system else _WORKER_GIT
        if sub not in allowed_subs:
            raise PolicyViolation(f"git {sub or '(none)'} not allowed for {role.value}")
        if sub == "push":
            _check_push(argv[2:])
        if sub == "remote" and argv[2:3] != ["get-url"]:
            raise PolicyViolation("git remote may only be read")
    elif prog == "uv":
        allowed_subs = _SYSTEM_UV if is_system else _WORKER_UV
        if sub not in allowed_subs:
            raise PolicyViolation(f"uv {sub or '(none)'} not allowed for {role.value}")
        if sub == "sync" and not is_system and not {"--locked", "--frozen"} & set(argv):
            raise PolicyViolation("workers must use `uv sync --locked` (no dependency changes)")


def _check_merge(args: list[str]) -> None:
    """Exactly `<number> --merge --match-head-commit <full commit>`."""
    fits = len(args) == 4 and args[0].isdigit() and args[1:3] == ["--merge", "--match-head-commit"]
    if not fits or not re.fullmatch(r"[0-9a-f]{40}", args[3]):
        raise PolicyViolation("a merge must name one pull request and the commit that was tested")


def _check_push(args: list[str]) -> None:
    for a in args:
        low = a.lower()
        if low in _DANGEROUS_PUSH_FLAGS or low.startswith("--force"):
            raise PolicyViolation(f"git push flag not allowed: {a}")
        # covers `main`, `HEAD:main`, `refs/heads/main`, `+main`
        ref = low.lstrip("+").split(":")[-1].removeprefix("refs/heads/")
        if ref in _PROTECTED_REFS or low.lstrip("+").split(":")[0] == "head":
            raise PolicyViolation(f"push to protected ref not allowed: {a}")
    if len([a for a in args if not a.startswith("-")]) < 2:
        raise PolicyViolation("git push must name a remote and an explicit branch")


def check_inspect_url(role: Role, url: str) -> None:
    """The UI inspector and the auditor open Colony's own pages on this PC and nothing else."""
    check_action(role, Action.INSPECT_UI)
    parts = urlsplit(url)
    own = parts.scheme == "http" and parts.hostname == "127.0.0.1" and not parts.username
    if not own or not parts.path.startswith("/dashboard"):
        raise PolicyViolation(f"{role.value} may only open Colony's dashboard: {url}")


def check_url(
    role: Role,
    url: str,
    method: str = "GET",
    allowlist: frozenset[str] = DEFAULT_WEB_ALLOWLIST,
) -> None:
    check_action(role, Action.WEB_FETCH)
    if method.upper() not in {"GET", "HEAD"}:
        raise PolicyViolation(f"HTTP {method} not allowed (read-only web access)")
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise PolicyViolation("only https URLs are allowed")
    if parts.username or parts.password:
        raise PolicyViolation("credentials in URLs are not allowed")
    host = (parts.hostname or "").lower()
    if not any(host == d or host.endswith("." + d) for d in allowlist):
        raise PolicyViolation(f"domain not on allowlist: {host}")
