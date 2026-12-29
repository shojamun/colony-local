"""Small, checkable tasks that mirror what workers actually do.

Used by the benchmark script (to pick models for the 12 GB card) and by the live
test suite (to catch regressions when prompts or models change).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

from colony.models import ChatMessage, Completion, ModelClient, strip_thinking


@dataclass(frozen=True)
class EvalCase:
    name: str
    prompt: str
    check: Callable[[str], bool]
    max_tokens: int = 256


def _json_city(text: str) -> bool:
    try:
        data = json.loads(text.strip().removeprefix("```json").removesuffix("```").strip())
    except ValueError:
        return False
    return (
        isinstance(data, dict)
        and str(data.get("city", "")).lower() == "paris"
        and str(data.get("country", "")).lower() == "france"
    )


CASES: tuple[EvalCase, ...] = (
    EvalCase(
        "json_format",
        'Return only a JSON object with keys "city" and "country" for: '
        "The Louvre is in Paris, France.",
        _json_city,
    ),
    EvalCase(
        "arithmetic",
        "What is 17 * 23? Answer with only the number.",
        lambda t: t.strip().rstrip(".") == "391",
    ),
    EvalCase(
        "classify",
        "Classify the sentiment as positive or negative. Answer with one word.\n"
        "Text: The build failed again and I lost an hour.",
        lambda t: t.strip().strip(".").lower() == "negative",
    ),
    EvalCase(
        "extract",
        "Extract the error code. Answer with only the code.\n"
        "Log: ERR-4821: disk quota exceeded on /var/data",
        lambda t: t.strip().strip("`.") == "ERR-4821",
    ),
    EvalCase(
        "follow_instruction",
        "Reply with exactly the word READY and nothing else.",
        lambda t: t.strip().strip(".") == "READY",
    ),
)


@dataclass(frozen=True)
class CaseResult:
    case: str
    passed: bool
    completion: Completion


WORKER_SYSTEM = (
    "You are a worker in an automated pipeline. Output only the answer in the requested "
    "format. No explanation, no reasoning, no preamble."
)


def run_case(
    client: ModelClient, model: str, case: EvalCase, system: str | None = WORKER_SYSTEM
) -> CaseResult:
    messages: list[ChatMessage] = [{"role": "user", "content": case.prompt}]
    if system:
        messages.insert(0, {"role": "system", "content": system})
    out = client.chat(model, messages, max_tokens=case.max_tokens, temperature=0.0)
    return CaseResult(case.name, case.check(strip_thinking(out.text)), out)
