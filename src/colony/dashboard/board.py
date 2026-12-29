"""Fold log events into who is doing what. Written by the executor agent (qwen3:14b)."""

from __future__ import annotations

from typing import Any

ACTIVITY = {
    "model.call": "thinking",
    "model.started": "thinking",
    "test.run": "testing",
    "worker.asked": "asking",
    "manager.answered": "answering",
    "manager.escalated": "asking you",
    "manager.triage": "triaging",
    "policy.refused": "refusing",
    "sandbox.rejected": "rejected",
    "gpu.yield": "pausing",
    "gpu.resume": "working",
}


def fold(events: list[dict[str, Any]], now: float, idle_s: float = 20.0) -> dict[str, Any]:
    agents: dict[str, dict[str, Any]] = {}
    jobs: dict[str, dict[str, Any]] = {}
    paused = False

    for event in events:
        if "event" not in event or "ts" not in event or not isinstance(event["ts"], (int, float)):
            continue

        event_type = event["event"]
        ts = event["ts"]

        # Process agent activity
        if "agent" in event and isinstance(event["agent"], str) and event["agent"]:
            agent = event["agent"]
            activity = ACTIVITY.get(event_type, "working")
            agents[agent] = {"activity": activity, "since": ts}

        # Process jobs
        if "task_id" in event:
            task_id = event["task_id"]
            if event_type == "job.submitted" and "job" in event:
                jobs[task_id] = {"name": event["job"], "stage": "queued"}
            elif event_type == "worker.claimed" and task_id in jobs:
                jobs[task_id]["stage"] = "working"
            elif event_type == "worker.finished" and task_id in jobs and "stage" in event:
                jobs[task_id]["stage"] = event["stage"]

        # Process paused state
        if event_type == "gpu.yield":
            paused = True
        elif event_type == "gpu.resume":
            paused = False

    # Update agent activity to "idle" if since is older than now - idle_s
    for agent in agents:
        if agents[agent]["since"] < now - idle_s:
            agents[agent]["activity"] = "idle"

    return {"agents": agents, "jobs": jobs, "paused": paused}
