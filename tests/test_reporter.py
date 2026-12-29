from __future__ import annotations

import json
from pathlib import Path

from colony import reporter
from colony.logs import EventLog, read_events
from colony.models import ChatMessage, Completion
from colony.schemas import Result, Role, TaskSpec
from colony.store import Store
from tests.conftest import FakeClock


class Scripted:
    def __init__(self, text: str) -> None:
        self.text = text
        self.prompts: list[str] = []

    def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
        self.prompts.append(messages[-1]["content"])
        return Completion(self.text, model, 100, 50, 900)


def _finish(store: Store, role: Role, task_id: str, ok: bool, output: str) -> None:
    claimed = store.claim(role, "w1")
    assert claimed is not None
    assert claimed.id == task_id
    assert store.complete(task_id, "w1", Result(task_id=task_id, ok=ok, output=output))


def _run(log: EventLog, clock: FakeClock, store: Store) -> tuple[str, str]:
    """Two jobs on one worker, shaped like real worker events: one done, one failed."""
    ok_q = store.enqueue(TaskSpec(role=Role.MANAGER, title="fizzbuzz", instructions="x"))
    bad_q = store.enqueue(TaskSpec(role=Role.MANAGER, title="feed", instructions="x"))
    log.emit("job.submitted", task_id=ok_q, job="fizzbuzz")
    log.emit("job.submitted", task_id=bad_q, job="feed")
    w = log.bind(worker="w1")
    clock.advance(1)
    w.emit("worker.claimed", agent="manager", task_id=ok_q)
    w.emit("job.started", task_id="p1", job="fizzbuzz", model="qwen3:8b")
    w.emit("model.call", agent="executor", model="qwen3:8b", latency_ms=3000, tokens_out=80)
    w.emit("test.run", agent="tester", passed=4, failed=0)
    w.emit("lint.run", agent="tester", fixed=False, issues=0)
    clock.advance(5)
    _finish(store, Role.MANAGER, ok_q, True, json.dumps({"lint_issues": []}))
    w.emit("worker.finished", task_id=ok_q, stage="done", attempts=1)
    w.emit("worker.claimed", agent="manager", task_id=bad_q)
    w.emit("job.started", task_id="p2", job="feed", model="qwen3:8b")
    pipe = store.enqueue(TaskSpec(role=Role.MANAGER, title="feed job", instructions="x"))
    prove = store.enqueue(
        TaskSpec(role=Role.TESTER, title="prove", instructions="x", parent_id=pipe)
    )
    _finish(store, Role.TESTER, prove, False, "FAILED test_limit - assert 6 == 5")
    w.emit("model.call", agent="executor", model="qwen3:8b", latency_ms=2000, tokens_out=60)
    w.emit("sandbox.rejected", agent="tester", detail="import of 'textwrap' is not allowed")
    w.emit("manager.triage", agent="manager", job="feed", action="retry_bigger", reason="stuck")
    w.emit("job.started", task_id=pipe, job="feed", model="qwen3:14b")
    w.emit("model.call", agent="executor", model="qwen3:14b", latency_ms=9000, tokens_out=120)
    w.emit("test.run", agent="tester", passed=3, failed=1)
    clock.advance(10)
    w.emit("worker.finished", task_id=bad_q, stage="failed", attempts=2)
    return ok_q, bad_q


def test_collect_gets_every_fact(log: EventLog, clock: FakeClock, store: Store) -> None:
    start = clock()
    _run(log, clock, store)
    events, _ = read_events(log.path)
    facts = reporter.collect(events, store, start, clock())
    h = facts["headline"]
    assert (h["jobs"], h["done"], h["failed"], h["workers"]) == (2, 1, 1, 1)
    assert h["model_calls"] == 3
    assert h["tokens"] == 260
    ok, bad = facts["jobs"]
    assert ok["name"] == "fizzbuzz"
    assert ok["rounds"] == [{"tests": "4 passed, 0 failed", "lint": 0}]
    assert ok["lint_issues"] == []
    assert ok["duration_s"] == 5
    assert bad["attempts"] == 2
    assert bad["models"] == ["qwen3:8b", "qwen3:14b"]
    assert bad["rounds"][0] == {"tests": "rejected by the sandbox"}
    assert bad["triages"] == ["retry_bigger: stuck"]
    assert "assert 6 == 5" in bad["failure"]
    assert {m["model"]: m["calls"] for m in facts["models"]} == {"qwen3:8b": 2, "qwen3:14b": 1}
    assert [m["text"] for m in facts["moments"]][-1] == "feed failed"


def test_window_excludes_other_runs(log: EventLog, clock: FakeClock, store: Store) -> None:
    _run(log, clock, store)
    clock.advance(100)
    start = clock()
    events, _ = read_events(log.path)
    assert reporter.collect(events, store, start, clock() + 1)["headline"]["jobs"] == 0


def test_build_with_narrative(log: EventLog, clock: FakeClock, store: Store) -> None:
    start = clock()
    _run(log, clock, store)
    story = {
        "summary": "One of two jobs passed.",
        "went_well": ["fizzbuzz passed first time"],
        "went_wrong": ["feed failed on a boundary"],
        "next": ["add a boundary example to the feed spec"],
    }
    model = Scripted("<think>hmm</think>" + json.dumps(story))
    r = reporter.build(store, log, start, clock(), title="Test run", client=model)
    assert r["narrative"]["summary"] == "One of two jobs passed."
    assert r["narrative"]["next"] == ["add a boundary example to the feed spec"]
    assert '"name": "feed"' in model.prompts[0]  # the model sees the facts
    md = reporter.markdown(r)
    assert "## What to do next" in md
    assert "| feed | failed | 2 | qwen3:8b, qwen3:14b |" in md
    assert "assert 6 == 5" in md


def test_bad_narrative_still_gives_a_report(log: EventLog, clock: FakeClock, store: Store) -> None:
    start = clock()
    _run(log, clock, store)
    r = reporter.build(store, log, start, clock(), client=Scripted("sorry, no"))
    assert r["narrative"] is None
    assert "ValueError" in r["narrative_error"]
    assert r["headline"]["jobs"] == 2
    assert "No narrative" in reporter.markdown(r)


def test_save_list_load(tmp_path: Path, log: EventLog, clock: FakeClock, store: Store) -> None:
    start = clock()
    _run(log, clock, store)
    out = tmp_path / "reports"
    a = reporter.build(store, log, start, clock(), title="first")
    b = reporter.build(store, log, start, clock(), title="second")  # same second
    reporter.save(a, out, log)
    reporter.save(b, out)
    assert a["id"] != b["id"]
    assert (out / f"{a['id']}.md").exists()
    listed = reporter.list_reports(out)
    assert {r["title"] for r in listed} == {"first", "second"}
    loaded = reporter.load(out, b["id"])
    assert loaded is not None
    assert loaded["title"] == "second"
    assert reporter.load(out, "../colony") is None
    assert reporter.load(out, "run-20260101-000000") is None
    events, _ = read_events(log.path)
    assert events[-1]["event"] == "report.written"
