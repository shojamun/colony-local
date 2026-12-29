"""Run the toy jobs end to end (executor + tester) and write a report.

Usage (Ollama running):
    uv run python scripts/run_toy.py --model qwen3:8b --rounds 3

Writes var/reports/toy-<model>.json and .md, and logs every stage to the normal event log, so
`colony review` and `colony health` see the run.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from colony.config import Settings
from colony.gpu import default_gate
from colony.logs import EventLog
from colony.models import OllamaClient
from colony.pipeline import JobReport, Stage, run_job
from colony.store import Store
from colony.toy_jobs import TOY_JOBS

THINK = {"on": True, "off": False, "default": None}


def render(model: str, think: str, reports: list[JobReport]) -> str:
    done = sum(r.stage is Stage.DONE for r in reports)
    first_try = sum(r.stage is Stage.DONE and len(r.rounds) == 1 for r in reports)
    lines = [
        f"# Toy run: {model} (think={think})",
        "",
        f"**{done}/{len(reports)} jobs done**, {first_try} on the first try. "
        f"Output tokens: {sum(r.tokens_out for r in reports)}. "
        f"Wall time: {sum(r.wall_ms for r in reports) / 1000:.1f}s.",
        "",
        "| Job | Result | Rounds | What happened |",
        "|---|---|---|---|",
    ]
    for r in reports:
        story = " → ".join(
            f"{x.outcome}"
            + (f" ({x.test_passed}✓ {x.test_failed}✗)" if x.outcome != "rejected" else "")
            for x in r.rounds
        )
        lines.append(f"| {r.name} | {r.stage.value} | {len(r.rounds)} | {story} |")
    failures = [(r, x) for r in reports for x in r.rounds if x.outcome != "passed"]
    if failures:
        lines += ["", "## Failure details", ""]
        for r, x in failures:
            last = x.detail.strip().splitlines()[-3:] if x.detail else []
            lines.append(f"- **{r.name}**, round {x.n} ({x.outcome}): " + " / ".join(last)[:300])
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen3:8b")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--think", choices=THINK, default="off")
    ap.add_argument("--no-gpu-yield", action="store_true", help="don't pause for games")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # Windows console

    settings = Settings.from_env()
    store = Store(settings.db_path)
    log = EventLog(settings.log_path)
    client = OllamaClient(settings.ollama_url, think=THINK[args.think])
    workspaces = settings.home / "workspaces"
    gate = None if args.no_gpu_yield else default_gate(store, log, settings.ollama_url)

    reports = [
        run_job(
            job,
            client=client,
            model=args.model,
            store=store,
            log=log,
            workspaces=workspaces,
            max_rounds=args.rounds,
            gate=gate,
        )
        for job in TOY_JOBS
    ]
    md = render(args.model, args.think, reports)
    out = settings.home / "reports"
    out.mkdir(parents=True, exist_ok=True)
    stem = f"toy-{args.model.replace(':', '-').replace('/', '-')}-think-{args.think}"
    (out / f"{stem}.md").write_text(md, encoding="utf-8")
    (out / f"{stem}.json").write_text(
        json.dumps([asdict(r) for r in reports], indent=2, default=str), encoding="utf-8"
    )
    print(md)
    print(f"report: {Path(out / stem)}.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
