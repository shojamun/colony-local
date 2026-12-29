"""Typed messages that every agent exchanges. Agents never pass free-form blobs to each other.

Keeping specs small and validated is the main lever for speed on local models: a worker
only ever sees one TaskSpec, so its context stays short.
"""

from __future__ import annotations

import time
from enum import StrEnum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


def new_id() -> str:
    return uuid4().hex


class Tier(StrEnum):
    SYSTEM = "system"
    MANAGEMENT = "management"
    WORKER = "worker"


class Role(StrEnum):
    # System tier: keeps the platform healthy. The only roles allowed to change system code.
    LOG_REVIEWER = "log_reviewer"
    EFFICIENCY = "efficiency"
    # Management tier: reviews work, gives instructions, answers questions on the user's behalf.
    FRONT_DESK = "front_desk"  # takes any request and gives it to the right teams
    MANAGER = "manager"
    BEST_PRACTICE = "best_practice"
    REPORTER = "reporter"  # reads everything, writes only reports
    SQUAD_LEAD = "squad_lead"  # middle management: one per worker team, reports upward
    QUALITY = "quality"  # checks finished work against the stack principles
    ART_DIRECTOR = "art_director"  # leads the art team: briefs it, makes its work one set
    UI_DESIGNER = "ui_designer"  # leads the UI team: tunes the theme, proposes bigger changes
    AUDITOR = "auditor"  # checks that Colony itself is sound; reads and reports, changes nothing
    # Worker tier: narrow, single-purpose subagents.
    RESEARCHER = "researcher"
    EXECUTOR = "executor"
    TESTER = "tester"
    UI_INSPECTOR = "ui_inspector"  # opens our own dashboard and measures it


ROLE_TIER: dict[Role, Tier] = {
    Role.LOG_REVIEWER: Tier.SYSTEM,
    Role.EFFICIENCY: Tier.SYSTEM,
    Role.FRONT_DESK: Tier.MANAGEMENT,
    Role.MANAGER: Tier.MANAGEMENT,
    Role.BEST_PRACTICE: Tier.MANAGEMENT,
    Role.REPORTER: Tier.MANAGEMENT,
    Role.SQUAD_LEAD: Tier.MANAGEMENT,
    Role.QUALITY: Tier.MANAGEMENT,
    Role.ART_DIRECTOR: Tier.MANAGEMENT,
    Role.UI_DESIGNER: Tier.MANAGEMENT,
    Role.AUDITOR: Tier.MANAGEMENT,
    Role.RESEARCHER: Tier.WORKER,
    Role.EXECUTOR: Tier.WORKER,
    Role.TESTER: Tier.WORKER,
    Role.UI_INSPECTOR: Tier.WORKER,
}


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    DEAD = "dead"  # out of attempts; needs a manager or a human


class TaskSpec(BaseModel):
    id: str = Field(default_factory=new_id)
    role: Role
    title: str = Field(min_length=1, max_length=200)
    # Hard cap keeps worker prompts small. Big inputs go in files referenced from `inputs`.
    instructions: str = Field(min_length=1, max_length=8000)
    inputs: dict[str, Any] = Field(default_factory=dict)
    parent_id: str | None = None
    priority: int = Field(default=5, ge=0, le=9, description="0 is most urgent")
    max_attempts: int = Field(default=3, ge=1, le=10)
    timeout_s: int = Field(default=300, ge=1, le=3600)


class Result(BaseModel):
    task_id: str
    ok: bool
    output: str = Field(default="", max_length=200_000)  # an answer of 12 parts, with its steps
    artifacts: list[str] = Field(default_factory=list)
    model: str | None = None
    tokens_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    latency_ms: int = Field(default=0, ge=0)


class Question(BaseModel):
    id: str = Field(default_factory=new_id)
    task_id: str | None = None
    asked_by: Role
    question: str = Field(min_length=1, max_length=4000)
    context: str = Field(default="", max_length=8000)


class Decision(BaseModel):
    question_id: str
    answered_by: Role
    answer: str = Field(min_length=1, max_length=8000)
    confidence: float = Field(ge=0.0, le=1.0)
    escalate: bool = False  # manager not confident: goes to Claude, then to the user


MessageKind = Literal["task", "result", "verification", "question", "decision", "note"]


class Message(BaseModel):
    id: str = Field(default_factory=new_id)
    kind: MessageKind
    sender: Role | None = None  # None means the user or the control plane
    recipient: Role | None = None
    task_id: str | None = None
    body: dict[str, Any] = Field(default_factory=dict)
    created_at: float = Field(default_factory=time.time)
