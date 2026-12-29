"""The resolver: the log reviewer, grown into an agent that fixes what keeps going wrong.

System tier (it runs as `log_reviewer`). Every tick it:

1. runs the log reviewer's rules (policy violations, error spikes, stuck and dead tasks);
2. groups recent failures by signature (`failures.classify`): sandbox rejections, failing
   tests, gate rejections, cut-off replies, efficiency alerts;
3. for a signature seen REPEAT times that it hasn't resolved lately, resolves it:
   - a known cause gets its playbook remedy: a lesson the executor gets in its prompt from
     then on;
   - anything else is escalated to the system tier (a Claude session working through a PR)
     with the evidence. So is any rejected art draft: the drawing rules are in the worker's
     prompt already, so breaking one again and again means the instructions are at fault.

Lessons are written by hand, never by a model: the three a model wrote were all wrong (one
called poses "activity names", one blamed hex codes for a tile that was one flat colour).

A lesson changes what agents are told, never system code: code changes still go through
PRs by the system tier.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from colony.failures import classify
from colony.lessons import Audience, add_lesson
from colony.logs import Event, EventLog, read_since
from colony.reviewer import Finding, LogReviewer
from colony.sandbox import ALLOWED_IMPORTS
from colony.schemas import Message, Role
from colony.store import Store

REPEAT = 3  # a signature must show up this often in the window before it is acted on
WINDOW_S = 1800.0
RESOLVE_AGAIN_S = 6 * 3600.0

_ALLOWED = ", ".join(sorted(ALLOWED_IMPORTS - {"__future__"}))


@dataclass(frozen=True)
class Remedy:
    audience: Audience
    lesson: str
    action: str = ""  # anything done besides the lesson


def playbook(sig: str) -> Remedy | None:
    """Known causes and their fixes."""
    if sig == "token_limit":
        return Remedy(
            "executor",
            "Keep the module compact: build repeated data with loops or comprehensions "
            "instead of writing every value out by hand.",
            "the pipeline already doubles the reply budget after a cut-off (up to 6144 tokens)",
        )
    if sig.startswith("forbidden_import:"):
        mod = sig.split(":", 1)[1]
        return Remedy(
            "executor",
            f"Never import {mod}: the sandbox refuses it. Allowed imports: {_ALLOWED}. "
            "Write the logic yourself.",
        )
    if sig.startswith("forbidden:"):
        name = sig.split(":", 1)[1]
        return Remedy(
            "executor",
            f"Never use {name}: the sandbox refuses it. Plain data, loops "
            "and comprehensions are enough.",
        )
    if sig == "syntax":
        return Remedy(
            "executor",
            "Reply with one complete ```python block, and close every string, bracket "
            "and triple quote.",
        )
    return None


def _evidence(e: Event) -> tuple[str, Audience | None] | None:
    """The failure text in an event, and who a lesson could help."""
    kind = e.get("event")
    if kind == "sandbox.rejected":
        return str(e.get("detail", "")), "executor"
    if kind == "test.run" and e.get("detail"):
        return str(e["detail"]), "executor"
    if kind == "budget.raised":
        return "reply hit the token limit", "executor"
    if kind == "plan.rejected":
        return str(e.get("reason", "")), None
    return None


@dataclass
class Resolver:
    store: Store
    log: EventLog
    reviewer: LogReviewer
    window_s: float = WINDOW_S
    resolved: list[dict[str, Any]] = field(default_factory=list)

    def tick(self, now: float) -> list[Finding]:
        findings = self.reviewer.run_once()
        clusters: dict[tuple[str, Audience | None], list[str]] = defaultdict(list)
        for e in read_since(self.log.path, now - self.window_s):
            got = _evidence(e)
            if got is None:
                continue
            text, who = got
            sig, what = classify(text)
            if sig.startswith("test:") or (sig == "other" and who == "executor"):
                continue  # one job's own test, or nothing to go on: not a pattern to teach
            if sig == "other":  # unlike failures nobody has a name for are not one failure
                sig += ":" + "_".join(re.findall(r"[a-z]+", what.lower())[:6])
            clusters[(sig, who)].append(text)
        for (sig, who), texts in clusters.items():
            if len(texts) < REPEAT or self._recent(sig, now):
                continue
            remedy = playbook(sig) if who else None
            if remedy is None:
                self._escalate(sig, texts, now)
            else:
                self._apply(sig, remedy, len(texts), now)
        return findings

    def _recent(self, sig: str, now: float) -> bool:
        raw = self.store.kv_get(f"resolved:{sig}")
        return raw is not None and now - float(raw) < RESOLVE_AGAIN_S

    def _apply(self, sig: str, r: Remedy, seen: int, now: float) -> None:
        add_lesson(self.store, r.audience, sig, r.lesson)
        self.store.kv_set(f"resolved:{sig}", str(now))
        item: dict[str, Any] = {
            "signature": sig,
            "seen": seen,
            "audience": r.audience,
            "lesson": r.lesson,
            "action": r.action,
        }
        self.resolved.append(item)
        self.log.emit(
            "resolver.resolved",
            agent="log_reviewer",
            signature=sig,
            seen=seen,
            audience=r.audience,
            lesson=r.lesson,
            action=r.action,
        )

    def _escalate(self, sig: str, texts: list[str], now: float) -> None:
        self.store.kv_set(f"resolved:{sig}", str(now))  # don't escalate the same thing every tick
        body: dict[str, Any] = {
            "signature": sig,
            "seen": len(texts),
            "examples": [t[-300:] for t in texts[-3:]],
        }
        self.store.post(
            Message(
                kind="note",
                sender=Role.LOG_REVIEWER,
                recipient=Role.LOG_REVIEWER,
                body={"needs_system_change": True, **body},
            )
        )
        self.log.emit(
            "resolver.escalated",
            level="warn",
            agent="log_reviewer",
            signature=sig,
            seen=len(texts),
            example=json.dumps(body["examples"][-1:])[:300],
        )
