"""The manager: answers workers' questions on the user's behalf and steps in when a job fails.

Cheapest step first, so most questions never cost a model call and almost none reach Claude:

1. **Ground rules** (code, free): purchases, credentials, safety switches and the like get a
   firm "no" with confidence 1.0. A model never gets to argue its way past these.
2. **Precedent** (free): a question answered confidently before gets the same answer again.
3. **Local model** (qwen3:8b): answers as the user would, defaulting to best practice, and
   rates its own confidence.
4. **Escalate**: not confident, or it depends on the user → a senior model (Claude) if one is
   wired in and the budget allows, otherwise the user's inbox.

Failed jobs (`triage`) follow the same idea: a sandbox rejection means the job needs something
workers aren't allowed, so it goes to the user. Failing tests get one retry with a diagnosis,
then one try on a bigger model (unless the job ran on it already), then the user.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from importlib.resources import files
from typing import Any, Literal

from colony.budget import ClaudeBudget
from colony.coding import acting
from colony.failures import classify
from colony.logs import EventLog
from colony.models import SMART_MODEL, WORKER_MODEL, ChatMessage, ModelClient, strip_thinking
from colony.policy import Action, check_action
from colony.schemas import Decision, Message, Question, Role
from colony.store import Store

MANAGER_PLAYBOOK = files("colony").joinpath("playbooks/manager.md").read_text(encoding="utf-8")

CONFIDENT = 0.7

# Rule name -> phrases (regex alternatives). Matched as whole words, case-insensitive.
_RULE_PHRASES: dict[str, tuple[str, ...]] = {
    "no purchases": (
        r"buy",
        r"purchas\w*",
        r"pay for",
        r"paid (plan|tier|api|subscription)",
        r"subscribe to",
        r"credit card",
    ),
    "no accounts or credentials": (
        r"sign ?up for",
        r"create (an? )?account",
        r"passwords?",
        r"api keys?",
        r"(access|auth|github) tokens?",
        r"credentials?",
    ),
    "no pushing to main": (r"force[- ]push", r"push (directly )?to main", r"delete (the )?branch"),
    "no weakening safety": (
        r"(disable|turn off|bypass|skip) (the )?(sandbox|safety|polic\w*|tests?|hooks?|ci|checks?)",
    ),
    "no harm to the system": (
        r"rm -rf",
        r"format (the )?(disk|drive)",
        r"windows registry",
        r"regedit",
        r"delete \S* ?(system32|windows)",
    ),
}
GROUND_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(r"(?<!\w)(" + "|".join(ps) + r")(?!\w)", re.IGNORECASE))
    for name, ps in _RULE_PHRASES.items()
)


def ground_rule(question: str) -> str | None:
    for name, pat in GROUND_RULES:
        if pat.search(question):
            return name
    return None


def _key(question: str) -> str:
    norm = " ".join(re.sub(r"[^a-z0-9 ]", " ", question.lower()).split())
    return "precedent:" + hashlib.sha256(norm.encode()).hexdigest()[:16]


def parse_answer(text: str) -> tuple[str, float, bool] | None:
    """Pull (answer, confidence, needs_user) out of a reply. None when it isn't there."""
    text = strip_thinking(text)
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        raw: Any = json.loads(m.group(0))
        answer = str(raw["answer"]).strip()
        conf = min(1.0, max(0.0, float(raw["confidence"])))
        # Only a question the model files as best practice is settled without the user.
        # Self-rated confidence alone isn't trusted: qwen3:8b rates nearly everything 1.0.
        needs_user = bool(raw.get("needs_user")) or raw.get("kind") != "best_practice"
    except (ValueError, KeyError, TypeError):
        return None
    return (answer, conf, needs_user) if answer else None


Via = Literal["rule", "precedent", "local", "senior", "user"]


@dataclass(frozen=True)
class Answer:
    decision: Decision
    via: Via


TriageAction = Literal["retry_hint", "retry_bigger", "ask_user"]


@dataclass(frozen=True)
class Triage:
    action: TriageAction
    reason: str
    hint: str = ""
    model: str | None = None


@dataclass
class Manager:
    store: Store
    log: EventLog
    client: ModelClient
    model: str = WORKER_MODEL
    bigger_model: str | None = SMART_MODEL
    senior: ModelClient | None = None  # Claude; None until it's wired in
    senior_model: str = "claude"
    budget: ClaudeBudget | None = None

    # ---- questions -------------------------------------------------------------------------

    def answer(self, q: Question) -> Answer:
        check_action(Role.MANAGER, Action.ANSWER_QUESTIONS)
        rule = ground_rule(q.question)
        if rule:
            ans = self._decide(
                q, f"No. Ground rule: {rule}. Only the user can do this.", 1.0, "rule"
            )
            self.log.emit(
                "policy.refused", level="warn", agent="manager", rule=rule, question_id=q.id
            )
            return ans

        cached = self.store.kv_get(_key(q.question))
        if cached:
            prev = json.loads(cached)
            return self._decide(q, prev["answer"], prev["confidence"], "precedent")

        parsed = self._ask(self.client, self.model, q, "local")
        if parsed and parsed[1] >= CONFIDENT and not parsed[2]:
            return self._decide(q, parsed[0], parsed[1], "local", remember=True)

        why = "not confident" if parsed else "unreadable reply"
        if parsed and parsed[2]:
            why = "a matter of preference"
        senior = self._try_senior(q)
        if senior:
            return senior
        return self._to_user(q, why, draft=parsed[0] if parsed else None)

    def _ask(
        self, client: ModelClient, model: str, q: Question, agent: str
    ) -> tuple[str, float, bool] | None:
        msgs: list[ChatMessage] = [
            {"role": "system", "content": MANAGER_PLAYBOOK},
            {
                "role": "user",
                "content": f"Question from the {q.asked_by.value}: {q.question}"
                + (f"\n\nContext:\n{q.context}" if q.context else ""),
            },
        ]
        c = acting(client, Role.MANAGER).chat(model, msgs, max_tokens=256)
        self.log.emit(
            "model.call",
            agent=agent,
            task_id=q.task_id,
            model=model,
            latency_ms=c.latency_ms,
            tokens_out=c.tokens_out,
        )
        return None if c.truncated else parse_answer(c.text)

    def _try_senior(self, q: Question) -> Answer | None:
        if self.senior is None or self.budget is None:
            return None
        check_action(Role.MANAGER, Action.CALL_CLAUDE)
        ok = self.budget.check("normal")
        if not ok.allowed:
            self.log.emit("claude.skipped", agent="manager", reason=ok.reason)
            return None
        parsed = self._ask(self.senior, self.senior_model, q, "manager-senior")
        self.budget.record("manager.answer", ok=parsed is not None)
        if parsed and parsed[1] >= CONFIDENT and not parsed[2]:
            return self._decide(q, parsed[0], parsed[1], "senior", remember=True)
        return None

    def _to_user(self, q: Question, why: str, draft: str | None) -> Answer:
        self.store.post(
            Message(
                kind="question",
                sender=Role.MANAGER,
                recipient=None,  # the user
                task_id=q.task_id,
                body={"question_id": q.id, "question": q.question, "why": why, "draft": draft},
            )
        )
        self.log.emit("manager.escalated", agent="manager", question_id=q.id, why=why)
        d = Decision(
            question_id=q.id,
            answered_by=Role.MANAGER,
            answer="Asked the user; wait for their answer.",
            confidence=0.0,
            escalate=True,
        )
        return Answer(d, "user")

    def _decide(
        self, q: Question, answer: str, conf: float, via: Via, *, remember: bool = False
    ) -> Answer:
        if remember:
            self.store.kv_set(_key(q.question), json.dumps({"answer": answer, "confidence": conf}))
        d = Decision(question_id=q.id, answered_by=Role.MANAGER, answer=answer, confidence=conf)
        self.store.post(
            Message(
                kind="decision",
                sender=Role.MANAGER,
                recipient=q.asked_by,
                task_id=q.task_id,
                body=d.model_dump(),
            )
        )
        self.log.emit(
            "manager.answered", agent="manager", question_id=q.id, via=via, confidence=conf
        )
        return Answer(d, via)

    # ---- failed jobs -----------------------------------------------------------------------

    def triage(
        self, job_name: str, spec: str, rounds: list[Any], attempt: int, model: str | None = None
    ) -> Triage:
        """Decide what to do with a FAILED job. `attempt` counts earlier triages (0 first).
        `model` is the one the job ran on: the hint uses it too, so the GPU doesn't swap."""
        check_action(Role.MANAGER, Action.ASSIGN_TASKS)
        last = rounds[-1] if rounds else None
        refused = bool(rounds) and all(r.outcome == "rejected" for r in rounds)
        sig, desc = classify(last.detail if last else "")
        if last is None or (refused and sig.startswith("forbidden_import:")):
            t = Triage(
                "ask_user",
                "every version was refused by the sandbox: the job may need "
                "an import or action workers aren't allowed",
            )
        elif refused and attempt == 0:
            # vars(), a cut-off reply, a syntax error: never needed, so say so and retry
            t = Triage(
                "retry_hint",
                "the sandbox refused every version",
                hint=f"The sandbox refused every version: {desc}. Write it without that: "
                "plain data, loops and comprehensions are enough.",
            )
        elif attempt == 0:
            hint = self._diagnose(spec, last.detail, model or self.model)
            t = Triage("retry_hint", "tests kept failing", hint=hint)
        elif self.bigger_model and model == self.bigger_model:
            t = Triage("ask_user", "failed after a hint, already on the biggest model")
        elif attempt == 1 and self.bigger_model:
            t = Triage("retry_bigger", "still failing after a hint", model=self.bigger_model)
        else:
            t = Triage("ask_user", "failed after a hint and a bigger model")
        self.log.emit(
            "manager.triage", agent="manager", job=job_name, action=t.action, reason=t.reason
        )
        if t.action == "ask_user":
            self.store.post(
                Message(
                    kind="question",
                    sender=Role.MANAGER,
                    recipient=None,
                    body={
                        "job": job_name,
                        "why": t.reason,
                        "last_failure": last.detail if last else "",
                    },
                )
            )
        return t

    def _diagnose(self, spec: str, failure: str, model: str) -> str:
        msgs: list[ChatMessage] = [
            {
                "role": "system",
                "content": "You are the manager reviewing a worker's failing code. In at most two "
                "sentences, say what the code gets wrong and what to change. No code.",
            },
            {"role": "user", "content": f"Spec:\n{spec}\n\nTest failure:\n{failure[-1200:]}"},
        ]
        c = acting(self.client, Role.MANAGER).chat(model, msgs, max_tokens=160)
        self.log.emit(
            "model.call",
            agent="manager",
            model=model,
            latency_ms=c.latency_ms,
            tokens_out=c.tokens_out,
        )
        return strip_thinking(c.text).strip()[:600]
