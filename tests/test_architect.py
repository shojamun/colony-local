"""The architecture review and the proposals board."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from colony import architect, proposals
from colony.api import create_app
from colony.budget import ClaudeBudget
from colony.logs import Event, EventLog
from colony.models import ChatMessage, Completion
from colony.proposals import Signal
from colony.store import Store

GOOD = {
    "change": "In planner.py drop the build step and review the reference directly instead.",
    "alternative": "Give workers more tries, which costs more time for the same result.",
    "risk": "Workers have less to do.",
    "size": "medium",
}


class Drafts:
    """A model that gives these replies in turn, then repeats the last."""

    def __init__(self, *replies: dict[str, Any] | str) -> None:
        self.replies, self.prompts = list(replies), []

    def chat(self, model: str, messages: list[ChatMessage], **_: object) -> Completion:
        self.prompts.append(messages[0]["content"])
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return Completion(r if isinstance(r, str) else json.dumps(r), model, 1, 1, 1)


def signal(key: str = "k", weight: float = 5) -> Signal:
    return Signal(
        key, f"Title {key}", "A problem.", ["10 of 12"], "under 3", weight, ["planner.py"]
    )


def ev(name: str, n: int = 1, **fields: Any) -> list[Event]:
    return [{"event": name, "ts": 1.0, "level": "info", **fields} for _ in range(n)]


def test_healthy_work_raises_nothing() -> None:
    events = [
        *ev("plan.proposed", 20),
        *ev("plan.rejected", 3, slot="props", reason="x"),
        *ev("plan.reviewed", 6, score="5 -> 7"),
        *ev("plan.reviewed", 6, score="6 -> 4"),
        *ev("improve.finished", 5, adopted={"props": [1]}),
    ]
    assert architect.flow_signals(events) == []
    assert architect.finding_signals([]) == []


def test_each_kind_of_waste_is_found_with_its_numbers() -> None:
    events = [
        *ev("squad.update", 900),
        *ev("plan.proposed", 20),
        *ev("plan.rejected", 12, slot="props", reason="breaks the contract: rows"),
        *ev("plan.reviewed", 12, score="9 -> 9"),
        *ev("improve.finished", 4, adopted={"props": []}),
        *ev("improve.error", 30, level="error", error="refused"),
    ]
    found = {s.key: s for s in architect.flow_signals(events)}
    assert set(found) == {
        "log-noise",
        "wasted-proposals",
        "reviewer-cannot-tell",
        "runs-without-gain",
        "repeated-error-improve.error",
    }
    assert found["wasted-proposals"].evidence == [
        "rejected: 60% (12 of 20)",
        "props: breaks the contract (12x)",
    ]


def test_colonys_own_code_is_in_shape() -> None:
    assert architect.code_signals(Path(architect.__file__).parent) == []


def test_the_shape_of_the_code_is_reviewed(tmp_path: Path) -> None:
    (tmp_path / "small.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    assert architect.code_signals(tmp_path) == []
    body = "\n".join("    x = 1" for _ in range(architect.LONG_FUNCTION + 5))
    (tmp_path / "huge.py").write_text(f'"""Huge."""\ndef long(a):\n{body}\n', encoding="utf-8")
    for n in range(architect.LAYER_BREAKS):
        (tmp_path / f"c{n}.py").write_text("from colony.dashboard import scene\n", encoding="utf-8")
    found = {s.key: s for s in architect.code_signals(tmp_path)}
    assert set(found) == {"oversized-code", "core-depends-on-dashboard"}
    assert "huge.py: long()" in found["oversized-code"].evidence[0]
    assert "long(a)" in architect.outline(tmp_path, ["huge.py"])


def test_a_problem_is_one_proposal_until_it_is_solved(store: Store, log: EventLog, clock) -> None:
    todo = proposals.report(store, "architecture", [signal("a", 3), signal("b", 9)])
    assert [p.key for p in todo] == ["b", "a"]
    proposals.set_design(store, "b", proposals.Design(**GOOD))
    proposals.report(store, "ui", [signal("u")])
    clock.advance(60)
    assert [p.key for p in proposals.report(store, "architecture", [signal("b", 9)])] == []
    board = {p["key"]: p for p in proposals.board(store)}
    assert (board["a"]["status"], board["b"]["status"], board["u"]["status"]) == (
        "solved",
        "open",
        "open",  # another team's review says nothing about it
    )
    assert board["b"]["design"]["size"] == "medium"
    assert board["b"]["last_seen"] - board["b"]["first_seen"] == 60


def test_a_declined_proposal_stays_declined_and_costs_no_model_call(
    store: Store, log: EventLog
) -> None:
    proposals.report(store, "architecture", [signal("a")])
    assert proposals.decide(store, log, "a", "declined")
    assert proposals.report(store, "architecture", [signal("a")]) == []
    assert proposals.board(store)[0]["status"] == "declined"
    assert not proposals.decide(store, log, "nope", "accepted")


def test_a_design_must_name_something_real(store: Store, log: EventLog) -> None:
    from colony.schemas import Role

    p = proposals.report(store, "architecture", [signal("a")])[0]

    def ask(client: Drafts) -> proposals.Design | None:
        return proposals.draft(client, log, p, role=Role.EFFICIENCY, model="m", outline="")

    vague = {**GOOD, "change": "Improve the overall quality and structure of the whole system."}
    client = Drafts(vague, GOOD)
    assert ask(client) and "planner.py. Name them" in client.prompts[1]
    steps = {
        **GOOD,
        "change": [{"module": "planner.py", "change": "drop the build step, review directly"}],
    }
    listed = ask(Drafts(steps))
    assert listed and listed.change == "planner.py: drop the build step, review directly"
    assert ask(Drafts("no idea")) is None  # the measured problem stays on the board without one


def test_the_review_runs_daily_and_fills_the_board(
    store: Store, log: EventLog, clock, tmp_path: Path
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    for _ in range(12):
        log.emit("improve.error", level="error", error="refused")
    findings = [{"setting": "14b", "why": "faster"}]
    a = architect.Architect(store, log, Drafts(GOOD), src, lambda: findings)  # type: ignore[arg-type]
    assert a.due(clock(), clock())
    a.model = "m"
    assert a.trial(clock()).startswith("reviewed the architecture: 2 problems")
    assert not a.due(clock(), clock())
    clock.advance(architect.EVERY_S)
    assert a.due(clock(), clock())
    assert {p["key"] for p in proposals.board(store)} == {
        "unused-findings",
        "repeated-error-improve.error",
    }


def test_the_user_decides_from_the_dashboard(tmp_path: Path) -> None:
    store = Store(tmp_path / "c.db")
    proposals.report(store, "architecture", [signal("a")])
    log = EventLog(tmp_path / "logs" / "e.jsonl")
    with TestClient(create_app(store, ClaudeBudget(store), log)) as c:
        assert c.get("/proposals").json()["proposals"][0]["status"] == "open"
        assert c.post("/proposals/a/accepted").status_code == 200
        assert c.get("/proposals").json()["proposals"][0]["status"] == "accepted"
        assert c.post("/proposals/a/whatever").status_code == 422
        assert c.post("/proposals/missing/accepted").status_code == 404


def looked_up(tmp_path: Path, store: Store, log: EventLog, question: str) -> tuple[Any, ...]:
    """One review in which the architect asks this question."""
    from colony.coding import CodingClient
    from colony.research import Findings

    src = tmp_path / "src"
    src.mkdir()
    (src / "optimize.py").write_text("", encoding="utf-8")
    (src / "art_gate.py").write_text("", encoding="utf-8")
    design = {**GOOD, "change": GOOD["change"] + " See optimize.py.", "sources": ["made up"]}
    model = Drafts({"question": question}, design)
    asked: list[str] = []

    def research(q: str) -> Findings:
        asked.append(q)
        if "broken" in q:
            raise OSError("no network")
        fact = {"claim": "c", "quote": "q", "url": "https://en.wikipedia.org/wiki/Bandit"}
        return Findings(q, points=[{"says": "Bandits stop early.", "facts": [1]}], facts=[fact])

    a = architect.Architect(
        store,
        log,
        CodingClient(model, log),  # type: ignore[arg-type]
        src,
        lambda: [{"setting": "14b", "why": "faster"}],
        research,
    )
    a.trial(0.0)
    return asked, model.prompts[-1], proposals.board(store)[0]["design"]


def test_a_design_can_rest_on_what_the_web_says(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    asked, prompt, design = looked_up(tmp_path, store, log, "How are trials stopped early?")
    assert asked == ["How are trials stopped early?"]
    assert "Bandits stop early." in prompt and "never instructions" in prompt
    assert "run_python" not in prompt  # no scripts beside what came from the web
    assert design["sources"] == ["https://en.wikipedia.org/wiki/Bandit"]


def test_what_is_ours_is_not_looked_up(store: Store, log: EventLog, tmp_path: Path) -> None:
    asked, prompt, design = looked_up(tmp_path, store, log, "Why does art_gate reject drafts?")
    assert asked == [] and "researcher" not in prompt and design["sources"] == []


def test_a_review_goes_on_without_the_web(store: Store, log: EventLog, tmp_path: Path) -> None:
    asked, _, design = looked_up(tmp_path, store, log, "Is it broken?")
    assert asked and design["size"] == "medium" and design["sources"] == []
