from __future__ import annotations

from pathlib import Path

import pytest

from colony.policy import (
    SYSTEM_CODERS,
    Action,
    PolicyViolation,
    allowed,
    check_command,
    check_path,
    check_url,
)
from colony.schemas import ROLE_TIER, Role, Tier


@pytest.mark.parametrize("role", list(Role))
def test_only_system_tier_can_code_the_system(role: Role) -> None:
    is_system = ROLE_TIER[role] is Tier.SYSTEM
    assert allowed(role, Action.WRITE_SYSTEM_CODE) is is_system
    assert allowed(role, Action.OPEN_SYSTEM_PR) is is_system
    assert (role in SYSTEM_CODERS) is is_system


def test_workers_cannot_call_claude() -> None:
    for role in (Role.RESEARCHER, Role.EXECUTOR, Role.TESTER, Role.BEST_PRACTICE):
        assert not allowed(role, Action.CALL_CLAUDE)


def test_path_must_stay_in_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    assert check_path(Role.EXECUTOR, ws, "src/a.py", write=True) == ws.resolve() / "src/a.py"
    for bad in ("../x", str(tmp_path / "other.txt"), "a/../../x"):
        with pytest.raises(PolicyViolation):
            check_path(Role.EXECUTOR, ws, bad, write=True)


def test_symlink_escape_blocked(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "secret"
    outside.mkdir()
    link = ws / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not permitted on this machine")
    with pytest.raises(PolicyViolation):
        check_path(Role.EXECUTOR, ws, "link/file.txt", write=True)


def test_manager_cannot_write_files(tmp_path: Path) -> None:
    with pytest.raises(PolicyViolation):
        check_path(Role.MANAGER, tmp_path, "x", write=True)


@pytest.mark.parametrize(
    "argv",
    [
        ["pytest", "-q"],
        ["python", "-m", "pytest"],
        ["C:\\Python\\python.exe", "x.py"],
        ["git", "commit", "-m", "x"],
        ["uv", "sync", "--locked"],
    ],
)
def test_worker_allowed_commands(argv: list[str]) -> None:
    check_command(Role.EXECUTOR, argv)


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["powershell", "-c", "rm -r C:\\"],
        ["curl", "https://example.com"],
        ["pip", "install", "x"],
        ["git", "push", "origin", "feature"],
        ["uv", "add", "requests"],
        ["uv", "sync"],
        ["uv", "pip", "install", "x"],
    ],
)
def test_worker_blocked_commands(argv: list[str]) -> None:
    with pytest.raises(PolicyViolation):
        check_command(Role.EXECUTOR, argv)


def test_system_push_to_branch_only() -> None:
    check_command(Role.LOG_REVIEWER, ["git", "push", "origin", "fix/stuck-tasks"])
    for bad in (
        ["git", "push", "origin", "main"],
        ["git", "push", "origin", "HEAD:main"],
        ["git", "push", "origin", "+main"],
        ["git", "push", "origin", "refs/heads/master"],
        ["git", "push", "--force", "origin", "fix/x"],
        ["git", "push", "origin", "--delete", "fix/x"],
        ["git", "push", "origin", "HEAD"],
        ["git", "push"],
    ):
        with pytest.raises(PolicyViolation):
            check_command(Role.EFFICIENCY, bad)


def test_the_system_tier_may_open_pull_requests_and_merge_only_what_was_tested() -> None:
    check_command(Role.EFFICIENCY, ["gh", "pr", "create", "--draft"])
    check_command(Role.EFFICIENCY, ["git", "remote", "get-url", "origin"])
    check_command(Role.EFFICIENCY, ["gh", "run", "rerun", "5", "--failed"])
    tested = ["--merge", "--match-head-commit", "a" * 40]
    check_command(Role.EFFICIENCY, ["gh", "pr", "merge", "5", *tested])
    for bad in (
        ["gh", "pr", "merge", "5", *tested, "--admin"],
        ["gh", "pr", "merge", "5", "--auto", "--merge"],
        ["gh", "pr", "merge", "5", "--merge", "--match-head-commit", "main"],
        ["gh", "pr", "merge", *tested],
        ["gh", "pr", "merge", "5"],
        ["gh", "pr", "close", "5", "--delete-branch"],
        ["gh", "api", "repos/x/y/pulls/5/merge", "-X", "PUT"],
        ["gh", "repo", "delete", "x/y"],
        ["gh", "auth", "token"],
        ["gh", "workflow", "run", "ci"],
        ["gh"],
        ["git", "remote", "set-url", "origin", "https://example.com"],
    ):
        with pytest.raises(PolicyViolation):
            check_command(Role.EFFICIENCY, bad)
    for role in set(Role) - SYSTEM_CODERS:
        with pytest.raises(PolicyViolation):
            check_command(role, ["gh", "pr", "create"])


def test_researchers_have_no_command_line() -> None:
    with pytest.raises(PolicyViolation):
        check_command(Role.RESEARCHER, ["python", "x.py"])


def test_url_rules() -> None:
    check_url(Role.RESEARCHER, "https://docs.python.org/3/library/sqlite3.html")
    check_url(Role.RESEARCHER, "https://api.github.com/repos")  # subdomain of allowed
    for url, method in (
        ("http://docs.python.org/", "GET"),
        ("https://docs.python.org/", "POST"),
        ("https://shop.example.com/checkout", "GET"),
        ("https://user:pw@github.com/", "GET"),
        ("https://evilgithub.com/", "GET"),
    ):
        with pytest.raises(PolicyViolation):
            check_url(Role.RESEARCHER, url, method)
    with pytest.raises(PolicyViolation):
        check_url(Role.EXECUTOR, "https://docs.python.org/")


def test_reporter_only_reads_and_writes_reports(tmp_path: Path) -> None:
    reports = tmp_path / "reports"
    reports.mkdir()
    assert check_path(Role.REPORTER, reports, "run-1.json", write=True) == reports / "run-1.json"
    with pytest.raises(PolicyViolation):
        check_path(Role.REPORTER, reports, "../colony.db", write=True)
    for action in (
        Action.RUN_COMMAND,
        Action.CALL_CLAUDE,
        Action.WRITE_SYSTEM_CODE,
        Action.WEB_FETCH,
        Action.ASSIGN_TASKS,
    ):
        assert not allowed(Role.REPORTER, action)


def test_the_ui_inspector_opens_only_colonys_own_dashboard() -> None:
    from colony.policy import check_inspect_url

    check_inspect_url(Role.UI_INSPECTOR, "http://127.0.0.1:8765/dashboard/inspect?run=1")
    for bad in (
        "https://example.com/dashboard",
        "http://127.0.0.1:8765/pause",
        "http://127.0.0.1@example.com/dashboard",
        "file:///C:/dashboard",
    ):
        with pytest.raises(PolicyViolation):
            check_inspect_url(Role.UI_INSPECTOR, bad)
    with pytest.raises(PolicyViolation):
        check_inspect_url(Role.UI_DESIGNER, "http://127.0.0.1:8765/dashboard")


def test_the_ui_team_cannot_run_commands_or_touch_system_code(tmp_path: Path) -> None:
    for role in (Role.UI_DESIGNER, Role.UI_INSPECTOR):
        with pytest.raises(PolicyViolation):
            check_command(role, ["python", "x.py"])
    with pytest.raises(PolicyViolation):
        check_path(Role.UI_DESIGNER, tmp_path / "ui", "../../src/x.py", write=True)


def test_the_front_desk_hands_out_work_and_can_do_none_itself() -> None:
    can = {a for a in Action if allowed(Role.FRONT_DESK, a)}
    assert can == {Action.ASSIGN_TASKS, Action.RUN_SCRIPT}
