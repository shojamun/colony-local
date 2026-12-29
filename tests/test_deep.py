"""The deep review: honest numbers going in, and nothing made up coming out."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from colony import deep, proposals
from colony.budget import ClaudeBudget
from colony.logs import EventLog
from colony.store import Store


@pytest.fixture
def src(tmp_path: Path) -> Path:
    d = tmp_path / "src"
    d.mkdir()
    (d / "work.py").write_text(
        '"""Does the work."""\n\n\ndef retry(job):\n    return ask(job.spec,\n        job.error)\n',
        encoding="utf-8",
    )
    (tmp_path / "secret.py").write_text("password = 'not for the board'\n", encoding="utf-8")
    return d


def finding(**kw: Any) -> dict[str, Any]:
    return {
        "key": "blind-retry",
        "title": "Retries never see the code they fix",
        "problem": "The retry prompt has the error but not the version that caused it.",
        "evidence": ["the next round passed 25 of 214 times"],
        "code": [{"file": "work.py", "text": "return ask(job.spec, job.error)"}],
        "measure": "at least 30% of retries pass",
        "weight": 9,
        "design": {
            "change": "work.py: retry() also sends the last version of the module it asks about.",
            "alternative": "Start over without the error, which loses what was learned.",
            "risk": "Longer prompts.",
            "size": "small",
        },
        **kw,
    }


def send(store: Store, log: EventLog, src: Path, *items: dict[str, Any]) -> list[str]:
    return deep.submit(store, log, ClaudeBudget(store), src, json.dumps(items))


def test_a_checked_finding_goes_on_the_board(store: Store, log: EventLog, src: Path) -> None:
    assert send(store, log, src, finding()) == []
    (p,) = proposals.board(store)
    assert (p["key"], p["team"], p["status"]) == ("deep-blind-retry", "deep", "open")
    assert p["design"]["size"] == "small" and p["modules"] == ["work.py"]
    assert ClaudeBudget(store).snapshot()["used_7d"] == 1
    # a later review that no longer finds it closes it
    assert send(store, log, src, finding(key="something-else")) == []
    assert {p["key"]: p["status"] for p in proposals.board(store)} == {
        "deep-something-else": "open",
        "deep-blind-retry": "solved",
    }


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"code": [{"file": "work.py", "text": "return ask(job.everything)"}]}, "doesn't contain"),
        ({"code": [{"file": "gone.py", "text": "return ask(job.spec, job.error)"}]}, "there is no"),
        ({"code": [{"file": "../secret.py", "text": "password = 'not for the board'"}]}, "escapes"),
        ({"evidence": ["it happens a lot"]}, "no number"),
        ({"code": []}, "cite a source"),
        (
            {"code": [], "sources": [{"url": "a blog", "says": "it is a lot better than ours"}]},
            "url",
        ),
    ],
)
def test_what_isnt_so_is_refused(
    store: Store, log: EventLog, src: Path, change: dict[str, Any], why: str
) -> None:
    bad = send(store, log, src, finding(key="fine-one"), finding(**change))
    assert len(bad) == 1 and why in bad[0]
    assert proposals.board(store) == []  # all or nothing: a half list would close the rest


def test_the_brief_says_what_retries_really_achieve(
    store: Store, log: EventLog, src: Path, clock
) -> None:
    w = log.bind(worker="w1")
    clock.now = __import__("time").time()

    def test(failed: int) -> None:
        w.emit("test.run", passed=1, failed=failed, errors=0)

    w.emit("job.started", model="big")
    for failed in (1, 1, 0):
        test(failed)
    w.emit("manager.triage", action="retry_bigger")
    w.emit("job.started", model="big")
    w.emit("job.finished", stage="failed", wall_ms=120_000)
    clock.now += 60
    text = deep.brief(store, log, src)
    assert "after failed tests, the next round passed: 1 of 2 (50%)" in text
    assert (
        "'retry_bigger, but on the same model' saved the job: 0 of 1 (0%), typically 2.0 min"
        in text
    )
    assert "work.py (6 lines): Does the work." in text


def test_time_is_counted_per_state_and_not_while_colony_is_off() -> None:
    ev = [
        {"event": "improve.waiting", "reason": "resting", "ts": 0.0},
        {"event": "improve.started", "ts": 540.0},
        {"event": "up.stopped", "ts": 600.0},
        {"event": "up.started", "ts": 90_000.0},
    ]
    assert deep.time_use(ev, 90_000.0) == [
        "waiting: resting: 9 min (90%)",
        "running a plan: 1 min (10%)",
        "between jobs: 0 min (0%)",
    ]


def test_a_better_tool_cites_its_source_instead_of_code(
    store: Store, log: EventLog, src: Path
) -> None:
    page = {"url": "https://ollama.com/library/new", "says": "12B, a 7.7 GB download"}
    assert send(store, log, src, finding(key="try-new-model", code=[], sources=[page])) == []
    (p,) = proposals.board(store)
    assert p["modules"] == []
    assert p["evidence"][-1] == "https://ollama.com/library/new: 12B, a 7.7 GB download"
