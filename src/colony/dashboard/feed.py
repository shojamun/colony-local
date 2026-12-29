"""Activity feed lines. Written by the executor agent (qwen3:14b); the `< 5` boundary
was fixed in review (it kept writing `<= 5`)."""

from __future__ import annotations

from typing import Any


def ago(seconds: float) -> str:
    if seconds < 5:
        return "just now"
    if seconds < 60:
        return f"{int(seconds)}s ago"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    return f"{int(seconds // 3600)}h ago"


def line(event: dict[str, Any], now: float, names: dict[str, str]) -> str | None:
    if event["event"] == "job.submitted":
        job = event["job"]
        text = f"{job} queued"
    elif event["event"] == "worker.claimed":
        name = names.get(event["task_id"], "a job")
        text = f"manager picked up {name}"
    elif event["event"] == "model.call":
        agent = event["agent"]
        text = f"{agent} is thinking"
    elif event["event"] == "test.run":
        passed = event["passed"]
        failed = event["failed"]
        text = f"tester: {passed} passed, {failed} failed"
    elif event["event"] == "worker.asked":
        agent = event["agent"]
        question = event["question"]
        if len(question) > 60:
            question = question[:60] + "..."
        text = f"{agent} asked: {question}"
    elif event["event"] == "manager.answered":
        via = event["via"]
        text = f"manager answered ({via})"
    elif event["event"] == "manager.escalated":
        why = event["why"]
        text = f"manager is asking you ({why})"
    elif event["event"] == "worker.finished":
        name = names.get(event["task_id"], "a job")
        stage = event["stage"]
        text = f"{name} {stage}"
    elif event["event"] == "gpu.yield":
        text = handle_gpu_yield(event)
    elif event["event"] == "gpu.resume":
        text = "GPU is free, back to work"
    else:
        return None

    return f"{ago(now - event['ts'])} · {text}"


def handle_gpu_yield(event: dict[str, Any]) -> str:
    top = event["top"]
    if top is None:
        return "pausing: a game is using the GPU"
    else:
        return f"pausing: {top} is using the GPU"
