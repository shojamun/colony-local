"""Real-model checks. Skipped unless COLONY_LIVE=1; run on a machine with a GPU."""

from __future__ import annotations

import os

import pytest

from colony.evals import CASES, run_case
from colony.models import OllamaClient

pytestmark = pytest.mark.live

MODEL = os.environ.get("COLONY_LIVE_MODEL", "qwen3:8b")
MIN_PASS_RATE = float(os.environ.get("COLONY_LIVE_MIN_PASS", "0.8"))


def test_worker_model_meets_bar() -> None:
    client = OllamaClient(
        os.environ.get("COLONY_OLLAMA_URL", "http://127.0.0.1:11434"), think=False
    )
    results = [run_case(client, MODEL, c) for c in CASES]
    rate = sum(r.passed for r in results) / len(results)
    failed = [r.case for r in results if not r.passed]
    assert rate >= MIN_PASS_RATE, f"{MODEL} pass rate {rate:.0%}; failed: {failed}"
