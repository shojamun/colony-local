"""Where each agent walks to. Written by the executor agent (qwen3:8b)."""

from __future__ import annotations


def goal(agent: str, activity: str, paused: bool = False) -> str:
    if paused:
        return "breakroom"
    if activity == "testing":
        return "test_bench"
    if activity == "thinking" and agent == "executor":
        return "workbench"
    if activity == "asking":
        return "desk_manager"
    if activity == "asking you":
        return "inbox"
    return f"desk_{agent}"
