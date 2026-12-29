from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from colony.agents import JobSpec, extract_code
from colony.logs import EventLog, read_events
from colony.models import ChatMessage, Completion
from colony.pipeline import JobReport, Stage, run_job
from colony.store import Store
from colony.toy_jobs import TOY_JOBS

JOB = JobSpec(
    name="square",
    module="sq",
    spec="def sq(x: int) -> int\nReturn x squared.",
    tests="from sq import sq\n\ndef test_sq():\n    assert sq(3) == 9\n",
)
GOOD = "```python\ndef sq(x: int) -> int:\n    return x * x\n```"
WRONG = "```python\ndef sq(x: int) -> int:\n    return x + x\n```"
UNTYPED = "```python\ndef sq(x):\n    return x * x\n```"  # passes the tests, fails strict mypy
EVIL = "```python\nimport os\ndef sq(x):\n    os.remove('x')\n    return x * x\n```"


class Scripted:
    """Returns replies in order and records what the executor was told."""

    def __init__(self, *replies: str, truncate_first: bool = False) -> None:
        self.replies = list(replies)
        self.seen: list[list[ChatMessage]] = []
        self.truncate_first = truncate_first

    def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 512,
        temperature: float = 0.0,
        schema: dict[str, Any] | None = None,
    ) -> Completion:
        self.seen.append(messages)
        truncated = self.truncate_first and len(self.seen) == 1
        return Completion(self.replies.pop(0), model, 10, 20, 5, truncated=truncated)


def go(client: Scripted, store: Store, log: EventLog, tmp_path: Path, rounds: int = 3) -> JobReport:
    return run_job(
        JOB, client=client, model="m", store=store, log=log, workspaces=tmp_path, max_rounds=rounds
    )


def test_passes_first_try(store: Store, log: EventLog, tmp_path: Path) -> None:
    r = go(Scripted(GOOD), store, log, tmp_path)
    assert r.stage is Stage.DONE and [x.outcome for x in r.rounds] == ["passed"]
    assert store.counts()["done"] == 2  # one build task, one prove task
    events = [e["event"] for e in read_events(log.path)[0]]
    assert events[0] == "job.started" and events[-1] == "job.finished"
    assert "model.call" in events and "test.run" in events


def test_test_failure_feeds_back_real_output(store: Store, log: EventLog, tmp_path: Path) -> None:
    client = Scripted(WRONG, GOOD)
    r = go(client, store, log, tmp_path)
    assert r.stage is Stage.DONE and [x.outcome for x in r.rounds] == ["tests_failed", "passed"]
    feedback = client.seen[1][-1]["content"]
    assert "assert 6 == 9" in feedback  # actual vs expected, straight from pytest


def test_sandbox_rejects_before_anything_runs(store: Store, log: EventLog, tmp_path: Path) -> None:
    client = Scripted(EVIL, GOOD)
    r = go(client, store, log, tmp_path)
    assert [x.outcome for x in r.rounds] == ["rejected", "passed"]
    assert "import not allowed: os" in client.seen[1][-1]["content"]
    assert any(e["event"] == "sandbox.rejected" for e in read_events(log.path)[0])


def test_truncated_reply_is_rejected(store: Store, log: EventLog, tmp_path: Path) -> None:
    r = go(Scripted(GOOD, GOOD, truncate_first=True), store, log, tmp_path)
    assert [x.outcome for x in r.rounds] == ["rejected", "passed"]


def test_the_same_failure_twice_ends_it(store: Store, log: EventLog, tmp_path: Path) -> None:
    r = go(Scripted(WRONG, WRONG, GOOD), store, log, tmp_path)
    assert r.stage is Stage.FAILED and len(r.rounds) == 2
    r = go(Scripted(EVIL, WRONG, GOOD), store, log, tmp_path)  # two different ones don't
    assert r.stage is Stage.DONE and len(r.rounds) == 3
    r = go(Scripted(EVIL, EVIL, GOOD), store, log, tmp_path)
    assert r.stage is Stage.FAILED and len(r.rounds) == 2


def test_gives_up_after_max_rounds(store: Store, log: EventLog, tmp_path: Path) -> None:
    r = go(Scripted(WRONG, WRONG), store, log, tmp_path, rounds=2)
    assert r.stage is Stage.FAILED and len(r.rounds) == 2
    assert read_events(log.path)[0][-1]["stage"] == "failed"


def test_stage_order_is_enforced() -> None:
    r = JobReport(job_id="j", name="n", model="m")
    with pytest.raises(RuntimeError):
        r.move(Stage.DONE)  # can't finish without proving


def test_extract_code() -> None:
    assert extract_code("<think>x</think>Here:\n```python\na = 1\n```\nbye") == "a = 1\n"
    assert extract_code("a = 1") == "a = 1\n"


@pytest.mark.parametrize("job", TOY_JOBS, ids=lambda j: j.module)
def test_toy_job_tests_are_valid(job: JobSpec, tmp_path: Path) -> None:
    """Every toy job's tests must at least import and fail cleanly on a stub (no typos)."""
    from colony.agents import run_tester

    (tmp_path / f"{job.module}.py").write_text("", encoding="utf-8")
    run = run_tester(job, tmp_path)
    assert not run.ok and not run.timed_out


def test_lint_issues_go_back_to_the_executor(store: Store, log: EventLog, tmp_path: Path) -> None:
    client = Scripted(UNTYPED, GOOD)
    r = go(client, store, log, tmp_path)
    assert r.stage is Stage.DONE
    assert [x.outcome for x in r.rounds] == ["lint_failed", "passed"]
    told = client.seen[1][-1]["content"]
    assert "passes the tests" in told and "sq.py:1:" in told
    assert r.lint_issues == []
    assert "lint.run" in [e["event"] for e in read_events(log.path)[0]]


def test_lint_feedback_never_makes_the_result_worse(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    # The lint retry breaks the tests on the last round: keep the version that passed.
    r = go(Scripted(UNTYPED, WRONG), store, log, tmp_path, rounds=2)
    assert r.stage is Stage.DONE
    assert [x.outcome for x in r.rounds] == ["lint_failed", "tests_failed"]
    assert "x * x" in (Path(r.workspace) / "sq.py").read_text("utf-8")
    assert r.lint_issues


def test_out_of_rounds_with_only_lint_left_is_done(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    r = go(Scripted(UNTYPED), store, log, tmp_path, rounds=1)
    assert r.stage is Stage.DONE and r.lint_issues
