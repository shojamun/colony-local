"""The audit team finds what is planted, says when it can't look, and compares with last time."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import colony
from colony import audit, proposals
from colony.api import create_app
from colony.audit import AuditTeam, Found
from colony.budget import ClaudeBudget
from colony.cli import DASHBOARD
from colony.logs import Event, EventLog
from colony.policy import Action, PolicyViolation, allowed
from colony.schemas import Role
from colony.store import Store

SRC = Path(colony.__file__).parent


def ev(event: str, ts: float, agent: str = "executor", **kw: Any) -> Event:
    return {"event": event, "ts": ts, "agent": agent, **kw}


def call(ts: float, ms: int = 2000, load: int = 0, **kw: Any) -> Event:
    return ev("model.call", ts, model="m", latency_ms=ms, load_ms=load, **kw)


def keys(found: Found) -> list[str]:
    return [s.key for s in found.signals]


def test_timing() -> None:
    fine = [e for n in range(30) for e in (ev("model.started", n), call(n + 0.5))]
    fine += [ev("request.received", 40, task_id="a"), ev("request.answered", 41, task_id="a")]
    fine += [ev("request.received", 9000, task_id="b")]  # it is being worked on
    assert keys(audit.timing(fine, 9001)) == []

    assert keys(audit.timing([ev("a", 10), ev("b", 8)], 11)) == ["audit-timing-log"]
    assert keys(audit.timing([ev("log.malformed", 1)], 2)) == ["audit-timing-log"]
    silent = [call(n) for n in range(30)]
    assert keys(audit.timing(silent, 31)) == ["audit-timing-pairs"]
    # that was the code before the last start
    assert keys(audit.timing([*silent, ev("control_plane.started", 40)], 41)) == []
    with pytest.raises(ValueError, match="no log"):
        audit.timing([], 1)
    lost = audit.timing([ev("request.received", 0, task_id="a", request="Help me")], 9000)
    assert keys(lost) == ["audit-timing-lost"] and "Help me" in lost.signals[0].evidence


def test_building_remembers_what_defeats_it() -> None:
    def back(why: str, key: str = "asked-1") -> Event:
        return ev("builder.sent_back", 1, key=key, why=why)

    failed = [back("it changes nothing"), back("it hangs after 5 s"), back("it hangs after 7 s")]
    assert audit.building(failed, []).signals == []  # it isn't over yet
    first = audit.building([*failed, ev("builder.gave_up", 2, key="asked-1")], [])
    assert keys(first) == ["audit-building-wishes"]
    assert first.signals[0].evidence[1] == "2 drafts: it hangs after N s"
    quiet = audit.building([], [first.numbers])  # a day later it is still a weakness
    assert keys(quiet) == ["audit-building-wishes"] and quiet.numbers == {}
    assert audit.building([], [first.numbers, *[{}] * 6]).signals == []
    others = [back("x", "complex-a"), ev("builder.gave_up", 2, key="complex-a")]
    assert audit.building(others, []).numbers == {}


def test_efficiency() -> None:
    calls = [call(n) for n in range(30)]
    was = [{"executor on m": 2.0}] * 3
    first = audit.efficiency(calls, [])
    assert keys(first) == [] and first.numbers == {"executor on m": 2.0}
    assert keys(audit.efficiency(calls, was)) == []
    loading = [call(n, 27_000, 25_000) for n in range(30)]
    assert keys(audit.efficiency(loading, was)) == ["audit-efficiency-loading"]
    slow = [call(n, 4000) for n in range(30)]
    assert keys(audit.efficiency(slow, was)) == ["audit-efficiency-slower"]
    assert keys(audit.efficiency(slow, was[:2])) == []  # too little to compare with
    cut = [call(n, truncated=n % 2 == 0) for n in range(30)]
    assert keys(audit.efficiency(cut, was)) == ["audit-efficiency-cut-off"]


def test_upkeep(tmp_path: Path) -> None:
    src = tmp_path / "src" / "pkg"
    src.mkdir(parents=True)
    steps = "    {0} = []\n    for {1} in range(9):\n        {0}.append({1})\n        print({1})\n"
    one, two = steps.format("out", "n") + "    return out", steps.format("a", "b") + "    return a"
    (src / "a.py").write_text(f"def one():\n{one}\n\n\ndef nobody():\n    return 1\n")
    (src / "b.py").write_text(f"def two():\n{two}\n\n\nprint(two())\n")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "s.py").write_text("one()\n")  # used, only not in the package
    got = audit.code(src)
    assert keys(got) == ["audit-upkeep-unused", "audit-upkeep-twice"]
    assert got.signals[0].evidence == ["a.py:9 nobody"]
    assert got.signals[1].modules == ["a.py", "b.py"]

    home = tmp_path / "var"
    home.mkdir()
    (home / "big.out").write_bytes(b"x" * 3_000_000)
    log = home / "events.jsonl"
    assert audit.growth(home, log, 0.0, []).numbers == {"MB big.out": 3.0}
    assert keys(audit.growth(home, log, 0.0, [{"MB big.out": 2.0}])) == []
    assert keys(audit.growth(home, log, 0.0, [{"MB big.out": -300.0}])) == ["audit-upkeep-growth"]


class Site(httpx.BaseTransport):
    """The dashboard, without a server."""

    def __init__(self, client: TestClient) -> None:
        self.client = client

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        got = self.client.request(request.method, str(request.url), headers=dict(request.headers))
        return httpx.Response(got.status_code, content=got.content)


def site(tmp_path: Path) -> Site:
    store, log = Store(tmp_path / "s.db"), EventLog(tmp_path / "logs" / "events.jsonl")
    return Site(TestClient(create_app(store, ClaudeBudget(store), log, token="tok-123")))


def test_our_own_doors_are_shut_and_an_open_one_is_seen(tmp_path: Path) -> None:
    assert keys(audit.security(tmp_path, SRC, DASHBOARD, site(tmp_path))) == []
    anyone = httpx.MockTransport(lambda _: httpx.Response(200))
    got = audit.security(tmp_path, SRC, DASHBOARD, anyone)
    assert keys(got) == ["audit-security-door"] and len(got.signals[0].evidence) == 3
    with pytest.raises(PolicyViolation):
        audit.security(tmp_path, SRC, "http://example.com", anyone)


def test_a_token_in_a_log_is_reported_and_not_repeated(tmp_path: Path) -> None:
    (tmp_path / "logs").mkdir()
    (tmp_path / "remote_token").write_text("tok-123")
    (tmp_path / "logs" / "dashboard.out").write_text("GET /?token=tok-123")
    assert audit._shown(tmp_path) == ["the access token is in dashboard.out"]


def test_code_that_runs_what_it_is_given_is_seen(tmp_path: Path) -> None:
    (tmp_path / "x.py").write_text(
        "eval(a)\nsubprocess.run(a, shell=True)\nhttpx.get(a, verify=False)\nexecute(a)\n"
    )
    assert len(audit._unchecked(tmp_path)) == 3


def team(store: Store, log: EventLog, home: Path, transport: httpx.BaseTransport) -> AuditTeam:
    return AuditTeam(store, log, home, SRC, DASHBOARD, transport=transport)


def test_an_audit_is_kept_and_what_could_not_be_checked_stays_open(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no")

    def open_now() -> set[str]:
        return {p["key"] for p in proposals.board(store) if p["status"] == "open"}

    now = store.clock()
    anyone = httpx.MockTransport(lambda _: httpx.Response(200))
    assert team(store, log, tmp_path, anyone).due(now, now)
    team(store, log, tmp_path, anyone).trial(now)
    assert not team(store, log, tmp_path, anyone).due(now + 3600, now)
    assert "audit-security-door" in open_now()
    team(store, log, tmp_path, httpx.MockTransport(down)).trial(now)
    assert "audit-security-door" in open_now()  # not looked at isn't solved
    assert "failed" in audit.history(store)[-1]["checks"]["security"]
    team(store, log, tmp_path, site(tmp_path)).trial(now)
    assert "audit-security-door" not in open_now()
    assert len(audit.history(store)) == 3 and json.loads(store.kv_get(audit.HISTORY_KEY) or "")


def test_whoever_audits_changes_nothing() -> None:
    assert not any(
        allowed(Role.AUDITOR, a)
        for a in (Action.WRITE_WORKSPACE, Action.WRITE_SYSTEM_CODE, Action.OPEN_SYSTEM_PR)
    )
