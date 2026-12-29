from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from colony.api import create_app
from colony.budget import ClaudeBudget
from colony.logs import EventLog, read_events
from colony.reviewer import LogReviewer
from colony.store import Store


def client(store: Store, log: EventLog) -> TestClient:
    return TestClient(create_app(store, ClaudeBudget(store), log, LogReviewer(log, store)))


def test_task_roundtrip(store: Store, log: EventLog) -> None:
    with client(store, log) as c:
        r = c.post("/tasks", json={"role": "executor", "title": "t", "instructions": "x"})
        assert r.status_code == 201
        tid = r.json()["id"]
        got = c.get(f"/tasks/{tid}").json()
        assert got["status"] == "queued" and got["spec"]["title"] == "t"
        assert c.get("/tasks/nope").status_code == 404
        dup = {"id": tid, "role": "executor", "title": "t", "instructions": "x"}
        assert c.post("/tasks", json=dup).status_code == 409
    events = [e["event"] for e in read_events(log.path)[0]]
    assert events[0] == "control_plane.started" and "task.enqueued" in events


def test_rejects_invalid_task(store: Store, log: EventLog) -> None:
    with client(store, log) as c:
        bad = {"role": "janitor", "title": "t", "instructions": "x"}
        assert c.post("/tasks", json=bad).status_code == 422


def test_health_and_budget(store: Store, log: EventLog) -> None:
    with client(store, log) as c:
        h = c.get("/health").json()
        assert h["status"] == "ok" and h["tasks"]["queued"] == 0
        assert c.get("/budget").json()["used_7d"] == 0
        assert c.get("/findings").json() == []


def test_history_shows_every_plan_and_each_slots_memory(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    from colony import improve, memory

    reports = tmp_path / "reports"
    reports.mkdir()
    old = {  # from before memory: only the report says what happened
        "id": "run-20261219-153506",
        "title": "Art direction (20261219-144531)",
        "created": 1000.0,
        "since": 900.0,
        "headline": {},
        "art_direction": {"adopted": {"palette": [2], "tiles": []}},
    }
    (reports / f"{old['id']}.json").write_text(json.dumps(old), encoding="utf-8")
    for rnd, outcome in ((1, "kept the art in use"), (2, "adopted")):
        memory.remember(store, "decor", plan="20261221-100000", round=rnd, outcome=outcome, by="x")
    store.kv_set(improve.STATUS_KEY, json.dumps({"state": "waiting", "text": "the GPU is busy"}))
    app = create_app(store, ClaudeBudget(store), log, reports_dir=reports)
    with TestClient(app) as c:
        h = c.get("/history").json()
    new, older = h["plans"]
    assert [r["outcome"] for r in new["slots"]["decor"]] == ["kept the art in use", "adopted"]
    assert older["slots"] == {
        "palette": [{"round": 2, "outcome": "adopted"}],
        "tiles": [{"outcome": "kept"}],
    }
    assert older["report"] == "run-20261219-153506"
    assert h["slots"]["decor"]["tries"] == 2 and h["slots"]["decor"]["adoptions"] == 1
    assert h["now"]["loop"]["text"] == "the GPU is busy" and h["now"]["plan"] is None
