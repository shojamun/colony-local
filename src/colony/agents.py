"""Worker roles for phase 2: the executor writes code, the tester proves it.

The executor is the only role here that calls a model. The tester is deterministic: it writes
the job's acceptance tests next to the code and runs them in the sandbox.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from colony.coding import acting
from colony.models import ChatMessage, Completion, ModelClient, strip_thinking
from colony.policy import check_path
from colony.sandbox import TestRun, check_code, run_pytest
from colony.schemas import Role

EXECUTOR_PLAYBOOK = files("colony").joinpath("playbooks/executor.md").read_text(encoding="utf-8")
_FENCE = re.compile(r"```(?:python|py|javascript|js)?\s*\n(.*?)```", re.DOTALL)


@dataclass(frozen=True)
class JobSpec:
    name: str
    module: str  # file stem the code goes into, e.g. "roman"
    spec: str  # what to build: signatures and behavior, as the user would write it
    tests: str  # acceptance tests (pytest), owned by the tester, never shown to the executor
    max_tokens: int = 1024  # the executor's reply budget; data-heavy modules need more
    lessons: tuple[str, ...] = ()  # from the resolver: rules learned from repeated failures


_QUESTION_RE = re.compile(r"\s*QUESTION:\s*(\S.*)", re.DOTALL)


def extract_code(text: str) -> str:
    """Take the first fenced code block; fall back to the whole reply."""
    text = strip_thinking(text)
    m = _FENCE.search(text)
    return (m.group(1) if m else text).strip() + "\n"


def _with_lessons(playbook: str, lessons: tuple[str, ...]) -> str:
    if not lessons:
        return playbook
    rules = "\n".join(f"- {t}" for t in lessons)
    return f"{playbook}\n\nLessons from earlier failures (follow them):\n{rules}"


def executor_messages(job: JobSpec, feedback: str | None) -> list[ChatMessage]:
    msgs: list[ChatMessage] = [
        {"role": "system", "content": _with_lessons(EXECUTOR_PLAYBOOK, job.lessons)},
        {"role": "user", "content": f"Module: {job.module}.py\n\nSpec:\n{job.spec}"},
    ]
    if feedback:
        msgs.append({"role": "user", "content": feedback})
    return msgs


@dataclass(frozen=True)
class ExecOutcome:
    code: str
    problems: list[str]  # non-empty means the sandbox refused the code; nothing was run
    completion: Completion
    question: str | None = None  # the executor asked instead of writing code


def run_executor(
    client: ModelClient,
    model: str,
    job: JobSpec,
    workspace: Path,
    feedback: str | None = None,
    max_tokens: int = 1024,
) -> ExecOutcome:
    out = acting(client, Role.EXECUTOR).chat(
        model, executor_messages(job, feedback), max_tokens=max_tokens
    )
    asked = _QUESTION_RE.match(strip_thinking(out.text))
    if asked and not out.truncated:
        return ExecOutcome("", [], out, question=asked.group(1).strip()[:1000])
    code = extract_code(out.text)
    problems = check_code(code)
    if out.truncated:
        problems = ["reply hit the token limit before the code was complete", *problems]
    if not problems:
        target = check_path(Role.EXECUTOR, workspace, f"{job.module}.py", write=True)
        target.write_text(code, encoding="utf-8")
    return ExecOutcome(code, problems, out)


def run_tester(job: JobSpec, workspace: Path, timeout_s: float = 60.0) -> TestRun:
    target = check_path(Role.TESTER, workspace, f"test_{job.module}.py", write=True)
    target.write_text(job.tests, encoding="utf-8")
    return run_pytest(workspace, timeout_s=timeout_s)
