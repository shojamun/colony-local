"""Clicking an agent on the floor: it has to tell what that agent is really doing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from colony.api import create_app
from colony.budget import ClaudeBudget
from colony.chats import LIVE
from colony.coding import CodingClient, acting, without_code
from colony.dashboard import scene as dash
from colony.dashboard.peek import LINES, peek
from colony.frontdesk import ask
from colony.live import Live
from colony.logs import EventLog
from colony.models import ChatMessage, Completion
from colony.store import Store


def ev(event: str, ts: float, agent: str | None = None, **kw: Any) -> dict[str, Any]:
    return {"event": event, "ts": ts, "agent": agent, **kw}


def look(
    events: list[dict[str, Any]], name: str, now: float = 100.0, live: Any = None
) -> dict[str, Any]:
    return peek(events, name, now, lambda t: (f"words of {t}", f"chat of {t}"), lambda t: live)


def activity(events: list[dict[str, Any]], name: str, now: float = 100.0) -> str:
    return next(str(a["activity"]) for a in dash.scene(events, now)["agents"] if a["name"] == name)


def test_an_agent_is_busy_from_the_moment_a_model_starts_on_it() -> None:
    started = [ev("model.started", 50.0, "reporter", request_id="r1")]
    seen = look(started, "reporter", live={"by": "reporter", "text": "Once upon"})
    assert seen["busy"] and seen["since"] == 50.0 and seen["text"] == "Once upon"
    assert (seen["on"], seen["chat"]) == ("words of r1", "chat of r1")
    assert activity(started, "reporter") == "thinking"  # also when it takes over 20 s
    long = look(started, "reporter", live={"by": "reporter", "text": "word " * 300 + "end"})
    assert long["text"].startswith("\u2026 word ") and long["text"].endswith(" end")
    assert look(started, "reporter", live={"by": "squad_lead", "text": "x"})["text"] == ""
    assert not look(started, "quality")["busy"]


@pytest.mark.parametrize("how", ["request.stopped", "request.answered", "request.error", "crash"])
def test_an_agent_whose_answer_never_came_is_free_again(how: str) -> None:
    events, now = [ev("model.started", 50.0, "reporter", request_id="r1")], 300.0
    if how != "crash":
        events, now = [*events, ev(how, 51.0, "front_desk", task_id="r1")], 52.0
    assert not look(events, "reporter", now)["busy"]
    assert activity(events, "reporter", now) == "idle"


def test_the_first_squad_shows_the_work_on_requests() -> None:
    events = [
        ev("model.call", 90.0, "squad_lead", request_id="r1", latency_ms=1500),
        ev("test.run", 95.0, "tester", request_id="r1", passed=3, failed=0),
        ev("test.run", 96.0, "tester", worker="gone", passed=9, failed=9),
    ]
    assert activity(events[:2], "lead-1") == "thinking"
    assert look(events[:2], "tester-1")["recent"][0]["text"] == "Tests: 3 passed, 0 failed"
    running = [ev("worker.started", 80.0, worker="w2"), ev("worker.stopped", 97.0, worker="gone")]
    assert "9 passed" not in str(look([*running, *events], "tester-1")["recent"])


def test_lately_is_short_and_in_words() -> None:
    calls = [ev("model.call", 10.0 + i, "manager", request_id="a", latency_ms=1000) for i in (1, 2)]
    events = [
        *calls,
        ev("improve.waiting", 20.0, "manager", reason="all is well"),
        ev("improve.waiting", 21.0, "manager", reason="all is well"),
        ev("some.bookkeeping", 22.0, "manager"),
        ev("plan.kept", 23.0, "manager", reason="x" * 500),
        ev("plan.kept", None, "manager", reason="no time"),  # type: ignore[arg-type]
    ]
    recent = look(events, "manager")["recent"]
    assert [r["text"][:32] for r in recent] == [
        "Kept things as they are: " + "x" * 7,
        "Started nothing new: all is well",
        "Thought for 2 s in 2 goes",
    ]
    assert len(recent[0]["text"]) < 130 and recent[2]["on"] == "words of a"
    many = [ev("web.read", float(i), "researcher", url=f"u{i}") for i in range(50)]
    assert len(look(many, "researcher")["recent"]) == LINES
    assert look([], "nobody") == {
        **{"busy": False, "since": None, "on": "", "chat": None, "text": "", "recent": []}
    }


class Model:
    def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
        return Completion("hi", model, 1, 1, 1)


def test_the_start_of_a_call_says_who_and_whose_text_it_is(tmp_path: Path) -> None:
    log, live = EventLog(tmp_path / "e.jsonl"), Live()
    log.heard = live.event
    live.start()
    client = CodingClient(Model(), log)  # type: ignore[arg-type]
    client.chat("m", [{"role": "user", "content": "x"}])
    assert not log.path.exists()  # nobody in particular
    acting(client, "reporter").chat("m", [{"role": "user", "content": "x"}])
    without_code(acting(client, "squad_lead")).chat("m", [{"role": "user", "content": "x"}])
    acting(without_code(client), "reporter").chat("m", [{"role": "user", "content": "x"}])
    said = [json.loads(e)["agent"] for e in log.path.read_text("utf-8").splitlines()]
    assert said == ["reporter", "squad_lead", "reporter"]  # also those who may not run code
    news = live.news()
    assert news and news["by"] == "reporter"


def test_the_page_gets_it(tmp_path: Path) -> None:
    store, log = Store(tmp_path / "c.db"), EventLog(tmp_path / "logs" / "e.jsonl")
    task = ask(store, log, "a story about a fox")
    log.emit("model.started", agent="reporter", request_id=task)
    store.kv_set(LIVE + task, '{"by": "reporter", "text": "Russet"}')
    with TestClient(create_app(store, ClaudeBudget(store), log)) as c:
        got = c.get("/dashboard/agents/reporter").json()
        assert (got["busy"], got["on"], got["text"]) == (True, "a story about a fox", "Russet")
        assert c.get("/chats").json()[0]["id"] == got["chat"]
        assert c.get("/dashboard/agents/no-one").json()["recent"] == []
