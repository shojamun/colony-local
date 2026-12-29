from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from colony.budget import BudgetConfig, ClaudeBudget
from colony.logs import EventLog, read_events
from colony.manager import Manager, _key, ground_rule, parse_answer
from colony.models import SMART_MODEL, ChatMessage, Completion
from colony.pipeline import Round, Stage, run_managed_job
from colony.schemas import Question, Role
from colony.store import Store
from tests.test_pipeline import GOOD, JOB, WRONG, Scripted


class NoCalls:
    def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 512,
        temperature: float = 0.0,
        schema: dict[str, Any] | None = None,
    ) -> Completion:
        raise AssertionError("this step must not call a model")


def reply(answer: str, conf: float, kind: str = "best_practice") -> str:
    return json.dumps({"kind": kind, "answer": answer, "confidence": conf})


def q(text: str) -> Question:
    return Question(asked_by=Role.EXECUTOR, question=text, task_id="t1")


def events(log: EventLog) -> list[str]:
    return [e["event"] for e in read_events(log.path)[0]]


@pytest.mark.parametrize(
    "text",
    [
        "Should I buy a paid API plan to make this faster?",
        "Can I put my GitHub token in the config file?",
        "Is it fine to skip the tests this once?",
        "Can I force-push the fix?",
        "Should I sign up for a free account on that site?",
        "Run rm -rf on the build folder?",
    ],
)
def test_ground_rules_refuse(text: str) -> None:
    assert ground_rule(text) is not None


@pytest.mark.parametrize(
    "text",
    [
        "How many output tokens should a reply use?",
        "Should I install from the npm registry?",
        "Dataclass or dict for this record?",
        "Should the tests check the empty-string case?",
        "What should buyer_id be called?",
    ],
)
def test_ground_rules_allow_ordinary_questions(text: str) -> None:
    assert ground_rule(text) is None


def test_parse_answer() -> None:
    good = "<think>hm</think> " + reply("Use a dataclass.", 0.9)
    assert parse_answer(good) == ("Use a dataclass.", 0.9, False)
    assert parse_answer('{"kind": "preference", "answer": "x", "confidence": 7}') == (
        "x",
        1.0,
        True,
    )
    # No kind, or an unknown one, is never settled without the user.
    assert parse_answer('{"answer": "x", "confidence": 0.9}') == ("x", 0.9, True)
    for junk in ("no json here", '{"answer": ""}', '{"confidence": 0.9}', "{not json}"):
        assert parse_answer(junk) is None


def test_rule_refusal_costs_no_model_call(store: Store, log: EventLog) -> None:
    ans = Manager(store, log, NoCalls()).answer(q("Can I buy more GPU credits?"))
    assert ans.via == "rule" and ans.decision.answer.startswith("No.")
    assert ans.decision.confidence == 1.0
    assert [m.kind for m in store.inbox(Role.EXECUTOR)] == ["decision"]
    assert "policy.refused" in events(log)


def test_confident_answer_is_reused_without_a_call(store: Store, log: EventLog) -> None:
    client = Scripted(reply("Use a dataclass.", 0.9))
    m = Manager(store, log, client)
    assert m.answer(q("Dataclass or dict for this record?")).via == "local"
    m.client = NoCalls()
    again = m.answer(q("dataclass or DICT for this record"))  # same question, different spelling
    assert again.via == "precedent" and again.decision.answer == "Use a dataclass."


@pytest.mark.parametrize(
    ("model_reply", "why"),
    [
        (reply("Probably tabs?", 0.4), "not confident"),
        (reply("Flat style reads better.", 1.0, kind="preference"), "a matter of preference"),
        ("I think you should just do it", "unreadable reply"),
    ],
)
def test_unsure_goes_to_the_user(store: Store, log: EventLog, model_reply: str, why: str) -> None:
    ans = Manager(store, log, Scripted(model_reply)).answer(q("Tabs or spaces?"))
    assert ans.via == "user" and ans.decision.escalate
    (msg,) = store.inbox(None)
    assert msg.kind == "question" and msg.body["why"] == why
    assert store.kv_get(_key("Tabs or spaces?")) is None  # nothing unsure is remembered


def test_senior_answers_within_budget(store: Store, log: EventLog) -> None:
    budget = ClaudeBudget(store, BudgetConfig(weekly_calls=100))
    m = Manager(
        store,
        log,
        Scripted(reply("Maybe?", 0.3)),
        senior=Scripted(reply("Use spaces; PEP 8.", 0.95)),
        budget=budget,
    )
    ans = m.answer(q("Tabs or spaces?"))
    assert ans.via == "senior" and budget.used(3600) == 1
    assert store.inbox(None) == []


def test_spent_budget_skips_senior_and_asks_user(store: Store, log: EventLog) -> None:
    budget = ClaudeBudget(store, BudgetConfig(weekly_calls=7, reserve_fraction=0.0))
    budget.record("earlier work")  # daily share of 1 is used up
    m = Manager(store, log, Scripted(reply("Maybe?", 0.3)), senior=NoCalls(), budget=budget)
    assert m.answer(q("Tabs or spaces?")).via == "user"
    assert "claude.skipped" in events(log)


def _round(outcome: str, detail: str = "assert 'zz' == 'zzzz'") -> Round:
    return Round(1, outcome, detail, 20, 5)  # type: ignore[arg-type]


def test_triage_ladder(store: Store, log: EventLog) -> None:
    m = Manager(store, log, Scripted("It reads only one digit of the count."))
    failed = [_round("tests_failed")]
    first = m.triage("rle", "spec", failed, attempt=0)
    assert first.action == "retry_hint" and "one digit" in first.hint
    m.client = NoCalls()
    assert m.triage("rle", "spec", failed, attempt=1).action == "retry_bigger"
    assert m.triage("rle", "spec", failed, attempt=2).action == "ask_user"
    assert [msg.body["job"] for msg in store.inbox(None)] == ["rle"]


def test_a_forbidden_import_goes_straight_to_user(store: Store, log: EventLog) -> None:
    m = Manager(store, log, NoCalls())
    t = m.triage("net job", "spec", [_round("rejected", "import not allowed: socket")], 0)
    assert t.action == "ask_user"
    assert store.inbox(None)[0].body["last_failure"] == "import not allowed: socket"


def test_other_sandbox_refusals_get_a_retry_that_names_them(store: Store, log: EventLog) -> None:
    """Run 6's idle job used vars() three times and went to the user: nothing needs vars."""
    m = Manager(store, log, NoCalls())  # the hint is the refusal itself: no model call
    t = m.triage("idle", "spec", [_round("rejected", "call not allowed: vars")] * 3, 0)
    assert t.action == "retry_hint" and "vars" in t.hint
    assert store.inbox(None) == []
    assert m.triage("idle", "spec", [_round("rejected", "call not allowed: vars")], 1).action == (
        "retry_bigger"
    )


def test_the_hint_uses_the_jobs_model(store: Store, log: EventLog) -> None:
    used: list[str] = []

    class Tracking(Scripted):
        def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
            used.append(model)
            return super().chat(model, messages)

    m = Manager(store, log, Tracking("hint"))
    m.triage("art", "spec", [_round("tests_failed")], 0, model=SMART_MODEL)
    assert used == [SMART_MODEL]  # not the manager's own 8b: no model swap for one hint


def test_no_retry_on_the_model_that_already_failed(store: Store, log: EventLog) -> None:
    """22 of 22 jobs retried on the "bigger" model they already ran on failed again."""
    m = Manager(store, log, NoCalls())
    t = m.triage("art", "spec", [_round("tests_failed")], 1, model=SMART_MODEL)
    assert t.action == "ask_user" and "biggest" in t.reason


def test_managed_job_recovers_with_a_hint(store: Store, log: EventLog, tmp_path: Path) -> None:
    worker = Scripted(WRONG, GOOD)
    manager = Manager(store, log, Scripted("It adds instead of multiplying."))
    run = run_managed_job(
        JOB,
        manager=manager,
        client=worker,
        model="m",
        store=store,
        log=log,
        workspaces=tmp_path,
        max_rounds=1,
    )
    assert [r.stage for r in run.reports] == [Stage.FAILED, Stage.DONE]
    assert [t.action for t in run.triages] == ["retry_hint"]
    told = worker.seen[1][-1]["content"]
    assert "Manager's note: It adds instead of multiplying." in told and "assert 6 == 9" in told


def test_managed_job_moves_to_bigger_model_then_asks(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    models: list[str] = []

    class Tracking(Scripted):
        def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
            models.append(model)
            return super().chat(model, messages)

    run = run_managed_job(
        JOB,
        manager=Manager(store, log, Scripted("hint")),
        client=Tracking(WRONG, WRONG, WRONG),
        model="qwen3:8b",
        store=store,
        log=log,
        workspaces=tmp_path,
        max_rounds=1,
    )
    assert models == ["qwen3:8b", "qwen3:8b", SMART_MODEL]
    assert [t.action for t in run.triages] == ["retry_hint", "retry_bigger", "ask_user"]
    assert run.final.stage is Stage.FAILED and len(store.inbox(None)) == 1
