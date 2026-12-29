"""Agents know what is going on: they read far enough back, read the notes sent to them, keep
the lessons they need, and listen for events that really happen."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import colony
from colony.architect import note_signals
from colony.lessons import MAX_LESSONS, add_lesson, lessons
from colony.logs import EventLog, read_since
from colony.planner import digest
from colony.schemas import Message, Role
from colony.store import Store

NAME = re.compile(r"^[a-z_]+\.[a-z_]+$")


def _strings(node: ast.AST) -> set[str]:
    return {
        n.value
        for n in ast.walk(node)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and NAME.match(n.value)
    }


def test_no_agent_listens_for_an_event_nobody_sends() -> None:
    """The rule for forbidden actions once waited for an event that didn't exist."""
    # made by the log reader; a constant; from the state of a build
    sent: set[str] = {"log.malformed", "review.finding", "builder.gave_up"}
    heard: dict[str, str] = {}
    for path in Path(colony.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "emit":
                sent |= _strings(node.args[0]) if node.args else set()
            elif isinstance(node, ast.Compare | ast.Subscript):
                heard |= dict.fromkeys(_strings(node), path.name)
    families = {s.split(".")[0] for s in sent}
    missing = {n: f for n, f in heard.items() if n not in sent and n.split(".")[0] in families}
    assert missing == {}
    assert len(heard) > 30  # the check itself still finds what it looks for


def test_a_chatty_agent_cannot_hide_the_last_hour(log: EventLog, clock) -> None:
    log.emit("too.old")
    clock.advance(3600)
    log.emit("useful")
    for _ in range(3000):
        clock.advance(1)
        log.emit("chatter", text="x" * 200)
    seen = [e["event"] for e in read_since(log.path, clock() - 3500)]
    assert seen[0] == "useful" and len(seen) == 3001
    assert read_since(log.path.with_name("missing.jsonl"), 0) == []


def test_the_lesson_needed_most_survives_a_flood_of_new_ones(store: Store) -> None:
    for _ in range(3):
        add_lesson(store, "executor", "random", "Never import random.")
    for i in range(MAX_LESSONS * 2):
        add_lesson(store, "executor", f"one-off {i}", f"rule {i}")
    kept = lessons(store, "executor")
    assert "Never import random." in kept and len(kept) == MAX_LESSONS
    assert kept[0] == f"rule {MAX_LESSONS * 2 - 1}"  # the newest always gets in


def test_notes_are_read_once_and_summed_up(store: Store, clock) -> None:
    def note(sender: Role, **body: object) -> None:
        store.post(
            Message(
                kind="note",
                sender=sender,
                recipient=Role.MANAGER,
                body=body,
                created_at=clock(),
            )
        )

    for n in (1, 2):
        note(Role.SQUAD_LEAD, text=f"Squad {n}: stuck on 'art idle r1', round {n}; last problem: x")
    note(Role.QUALITY, issues=["art_idle.py: smallest change: art() is 167 lines"])
    note(Role.EFFICIENCY, rule="r", text="already in the stand-up")
    assert digest(store.unread(Role.MANAGER)) == [
        "Squad lead: stuck on 'art idle r1'; last problem: x (2x)",
        "Quality review: art_idle.py: smallest change: art() is N lines",
    ]
    clock.advance(1)
    assert store.unread(Role.MANAGER) == []


def test_the_system_tier_hears_about_what_lessons_cannot_fix() -> None:
    stuck = {"needs_system_change": True, "signature": "other", "seen": 4, "examples": ["boom"]}
    alert = {"rule": "slow", "text": "jobs take too long"}
    notes = [Message(kind="note", recipient=Role.LOG_REVIEWER, body=stuck)] * 2
    notes += [Message(kind="note", recipient=Role.LOG_REVIEWER, body=alert)] * 6
    assert [s.key for s in note_signals(notes)] == ["escalated-other", "standing-alert-slow"]
    assert note_signals(notes[2:4]) == []
