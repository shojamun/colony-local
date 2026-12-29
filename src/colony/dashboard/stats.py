"""Live counters per agent or worker. Written by the executor agent (qwen3:14b)."""

from __future__ import annotations

from typing import Any


def stats(events: list[dict[str, Any]], key: str = "agent") -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = {}
    for event in events:
        if "event" not in event:
            continue
        agent = event.get(key)
        if not agent or not isinstance(agent, str) or len(agent) == 0:
            continue
        if agent not in result:
            result[agent] = {
                "calls": 0,
                "tokens": 0,
                "model_ms": 0,
                "tests": 0,
                "done": 0,
                "failed": 0,
            }
        event_type = event["event"]
        if event_type == "model.call":
            result[agent]["calls"] += 1
            result[agent]["tokens"] += event.get("tokens_out", 0)
            result[agent]["model_ms"] += event.get("latency_ms", 0)
        elif event_type == "test.run":
            result[agent]["tests"] += 1
        elif event_type == "worker.finished":
            stage = event.get("stage")
            if stage == "done":
                result[agent]["done"] += 1
            elif stage == "failed":
                result[agent]["failed"] += 1
    return result
