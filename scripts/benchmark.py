"""Benchmark local models on worker-style tasks to pick sizes for the GPU.

Usage (Ollama running, models pulled):
    uv run python scripts/benchmark.py qwen3:4b qwen3:8b --repeats 3 --think off

Per model it reports pass rate, how many answers hit the token limit, median end-to-end
latency with the model already loaded, generation speed (tokens/s while generating, from
Ollama's own timing), and the one-off load time. Raw numbers go to var/bench.json.

Models are run one at a time and each is warmed up first, so a load from VRAM swapping
never lands inside a timed case.
"""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any

from colony.evals import CASES, run_case
from colony.models import ChatMessage, OllamaClient

THINK = {"on": True, "off": False, "default": None}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--think", choices=THINK, default="off")
    ap.add_argument("--url", default="http://127.0.0.1:11434")
    ap.add_argument("--out", default="var/bench.json")
    args = ap.parse_args()

    client = OllamaClient(args.url, think=THINK[args.think])
    report: dict[str, dict[str, Any]] = {}
    for model in args.models:
        warm: list[ChatMessage] = [{"role": "user", "content": "hi"}]
        load_ms = client.chat(model, warm, max_tokens=1).load_ms
        passes = truncated = total = reloads = 0
        latencies: list[int] = []
        speeds: list[float] = []
        failed: dict[str, int] = {}
        for _ in range(args.repeats):
            for case in CASES:
                r = run_case(client, model, case)
                c = r.completion
                total += 1
                passes += r.passed
                truncated += c.truncated
                reloads += c.load_ms > 500  # a reload inside a timed case is a bad sample
                latencies.append(c.latency_ms)
                if c.gen_tokens_per_s:
                    speeds.append(c.gen_tokens_per_s)
                if not r.passed:
                    failed[case.name] = failed.get(case.name, 0) + 1
        report[model] = {
            "pass_rate": passes / total,
            "truncated": truncated,
            "median_latency_ms": statistics.median(latencies),
            "median_gen_tokens_per_s": statistics.median(speeds) if speeds else 0.0,
            "load_ms": load_ms,
            "reloads_during_run": reloads,
            "runs": total,
            "failed_cases": failed,
        }

    print(f"think={args.think}  repeats={args.repeats}  cases={len(CASES)}")
    print(
        f"{'model':<14}{'pass':>6}{'trunc':>7}{'p50 ms':>8}{'gen tok/s':>11}{'load ms':>9}  failed"
    )
    for model, m in report.items():
        print(
            f"{model:<14}{m['pass_rate']:>6.0%}{m['truncated']:>7.0f}{m['median_latency_ms']:>8.0f}"
            f"{m['median_gen_tokens_per_s']:>11.1f}{m['load_ms']:>9.0f}  {m['failed_cases'] or '-'}"
        )
        if m["reloads_during_run"]:
            print(f"  warning: {m['reloads_during_run']:.0f} timed case(s) included a model reload")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"think": args.think, "models": report}, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
