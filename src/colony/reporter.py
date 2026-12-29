"""The reporter: writes a detailed report of what happened in a window of time.

Facts come from the event log and the task store, collected by code, so every number in a
report is exact. A local model then writes the narrative (summary, what went well, what went
wrong, what to do next) from those facts only. If the model is unavailable or its answer
is unusable, the report still has every fact and says the narrative is missing.

Reports are saved as JSON (for the dashboard's journal) and Markdown, under the reports
folder, which is the only place the reporter may write.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from colony.coding import acting
from colony.logs import Event, EventLog, read_since
from colony.models import SMART_MODEL, ChatMessage, ModelClient, strip_thinking
from colony.policy import check_path
from colony.schemas import Role
from colony.store import Store

REPORT_ID = re.compile(r"^run-\d{8}-\d{6}(-[a-z0-9]{1,12})?$")

Report = dict[str, Any]


# --- facts -------------------------------------------------------------------------------------


def _num(v: Any) -> float:
    return float(v) if isinstance(v, (int, float)) else 0.0


def _job(tid: str, name: str, worker: str, started: float) -> dict[str, Any]:
    return {
        "task_id": tid,
        "name": name,
        "worker": worker,
        "started": started,
        "finished": None,
        "stage": "running",
        "attempts": 0,
        "models": [],
        "pipelines": [],
        "rounds": [],
        "model_calls": 0,
        "tokens": 0,
        "model_s": 0.0,
        "triages": [],
        "questions": [],
        "rejections": [],
        "lint_issues": None,
        "failure": None,
    }


def _note(job: dict[str, Any], e: Event) -> None:
    """One thing that happened to a job."""
    kind = e.get("event")
    if kind == "model.call" and e.get("agent") == "executor":
        job["model_calls"] += 1
        job["tokens"] += int(_num(e.get("tokens_out")))
        job["model_s"] += _num(e.get("latency_ms")) / 1000
    elif kind == "job.started":
        job["attempts"] += 1
        job["models"].append(str(e.get("model", "?")))
        job["pipelines"].append(str(e.get("task_id")))
    elif kind == "test.run":
        job["rounds"].append({"tests": f"{e.get('passed', 0)} passed, {e.get('failed', 0)} failed"})
    elif kind == "lint.run" and job["rounds"]:
        job["rounds"][-1]["lint"] = int(_num(e.get("issues")))
    elif kind == "sandbox.rejected":
        job["rejections"].append(str(e.get("detail", ""))[:200])
        job["rounds"].append({"tests": "rejected by the sandbox"})
    elif kind == "manager.triage":
        job["triages"].append(f"{e.get('action')}: {e.get('reason', '')}")
    elif kind == "worker.asked":
        job["questions"].append(str(e.get("question", ""))[:300])


def collect(events: list[Event], store: Store | None, since: float, until: float) -> Report:
    """Everything that happened between `since` and `until`, as exact numbers."""
    window = [e for e in events if since <= _num(e.get("ts")) <= until]
    jobs: dict[str, dict[str, Any]] = {}
    current: dict[str, str] = {}  # worker -> job task it is on
    names: dict[str, str] = {}  # job task id -> job name
    workers: dict[str, Counter[str]] = defaultdict(Counter)
    models: dict[str, Counter[str]] = defaultdict(Counter)
    moments: list[dict[str, Any]] = []
    plan: list[dict[str, Any]] = []

    for e in window:
        kind, w, ts = e.get("event"), e.get("worker"), _num(e.get("ts"))
        if kind == "job.submitted":
            names[str(e.get("task_id"))] = str(e.get("job", "?"))
        if kind == "worker.claimed" and isinstance(w, str):
            tid = str(e.get("task_id"))
            current[w] = tid
            jobs[tid] = _job(tid, names.get(tid, "?"), w, ts)
        job = jobs.get(current.get(w, "")) if isinstance(w, str) else None
        if kind == "model.call":
            m = str(e.get("model", "?"))
            models[m]["calls"] += 1
            models[m]["tokens"] += int(_num(e.get("tokens_out")))
            models[m]["ms"] += int(_num(e.get("latency_ms")))
            if isinstance(w, str):
                workers[w]["calls"] += 1
                workers[w]["tokens"] += int(_num(e.get("tokens_out")))
        if job is not None:
            _note(job, e)
        if job is not None and kind == "worker.finished":
            job["finished"] = ts
            job["stage"] = str(e.get("stage", "?"))
            if isinstance(w, str):
                workers[w]["jobs"] += 1
                workers[w][job["stage"]] += 1
                current.pop(w, None)

        if kind in (
            "worker.finished",
            "manager.triage",
            "manager.escalated",
            "gpu.yield",
            "gpu.resume",
            "worker.error",
            "policy.refused",
        ) or str(kind).startswith("plan."):
            moments.append({"t": ts, "event": kind, "text": _moment(e, names)})
        if str(kind).startswith("plan."):
            plan.append({k: v for k, v in e.items() if k not in ("level", "agent", "task_id")})

    for job in jobs.values():
        if job["finished"] is not None:
            job["duration_s"] = round(job["finished"] - job["started"], 1)
        job["model_s"] = round(job["model_s"], 1)
        if store is not None:
            _add_store_detail(job, store)

    done = sum(1 for j in jobs.values() if j["stage"] == "done")
    failed = sum(1 for j in jobs.values() if j["stage"] == "failed")
    first = min((_num(e.get("ts")) for e in window), default=since)
    last = max((_num(e.get("ts")) for e in window), default=since)
    return {
        "since": since,
        "until": until,
        "headline": {
            "jobs": len(jobs),
            "done": done,
            "failed": failed,
            "other": len(jobs) - done - failed,
            "workers": len(workers),
            "active_s": round(last - first, 1),
            "model_calls": sum(c["calls"] for c in models.values()),
            "tokens": sum(c["tokens"] for c in models.values()),
            "claude_calls": sum(1 for e in window if e.get("agent") == "manager-senior"),
            "gpu_pauses": sum(1 for e in window if e.get("event") == "gpu.yield"),
        },
        "jobs": sorted(jobs.values(), key=lambda j: j["started"]),
        "models": [
            {"model": m, "calls": c["calls"], "tokens": c["tokens"], "seconds": c["ms"] / 1000}
            for m, c in sorted(models.items())
        ],
        "workers": [
            {"worker": w, **{k: c[k] for k in ("jobs", "done", "failed", "calls", "tokens")}}
            for w, c in workers.items()
        ],
        "plan": plan,
        "moments": moments,
    }


def _moment(e: Event, names: dict[str, str]) -> str:
    kind = e.get("event")
    if kind == "worker.finished":
        return f"{names.get(str(e.get('task_id')), 'a job')} {e.get('stage')}"
    if kind == "manager.triage":
        return f"triage on {e.get('job')}: {e.get('action')} ({e.get('reason')})"
    if kind == "gpu.yield":
        return f"paused for {e.get('top') or 'a game'}"
    if kind == "gpu.resume":
        return f"resumed after {e.get('paused_s', '?')} s"
    if str(kind).startswith("plan."):
        bits = [str(e.get(k)) for k in ("round", "job", "slot", "reason", "summary") if e.get(k)]
        return f"{kind}: " + " | ".join(bits)
    return str(kind)


def _add_store_detail(job: dict[str, Any], store: Store) -> None:
    rec = store.get(job["task_id"])
    if rec is not None and rec.result is not None:
        try:
            summary = json.loads(rec.result.output)
        except ValueError:
            summary = {}
        if isinstance(summary, dict):
            job["lint_issues"] = summary.get("lint_issues")
    if job["stage"] != "done":
        failing = [
            c.result.output
            for pid in job["pipelines"]
            for c in store.children(pid)
            if c.spec.role is Role.TESTER and c.result is not None and not c.result.ok
        ]
        if failing:
            job["failure"] = failing[-1][-800:]


# --- narrative ---------------------------------------------------------------------------------

_NARRATIVE_PROMPT = """You are the reporter for Colony, a team of AI agents. Below are the exact
facts of one run. Write the narrative of the report from these facts only: never invent a
number, a job or an event that is not in the facts. Be specific: name jobs, models and
numbers. Lead with the outcome that matters (if "context" is given, it says what the run
was for and what came of it). Explain causes. Do not praise speed, models or resilience.
Reply with JSON only, in this shape:
{"summary": "3-5 sentences", "went_well": ["..."], "went_wrong": ["..."], "next": ["..."]}
Each list has 2-5 short items. "next" holds concrete recommendations.

FACTS:
"""

_NARRATIVE_REMINDER = """

Now reply with the JSON object only (keys: summary, went_well, went_wrong, next). No
markdown, no explanation of the data format."""


def _brief(facts: Report, limit: int = 9000, context: dict[str, Any] | None = None) -> str:
    """The facts, compact enough for a local model's context.

    Repeated jobs are grouped by name. Full detail goes only to jobs that needed attention
    (failed, retried, escalated, rejected by the sandbox or left with lint issues).
    """
    groups: dict[str, Counter[str]] = defaultdict(Counter)
    notable = []
    for j in facts["jobs"]:
        g = groups[j["name"]]
        g["runs"] += 1
        g[j["stage"]] += 1
        g["attempts"] += j["attempts"]
        lint = j.get("lint_issues") or []
        g["lint_left"] += len(lint)
        if j["stage"] != "done" or j["attempts"] > 1 or j["triages"] or j["rejections"] or lint:
            notable.append(
                {
                    "name": j["name"],
                    "stage": j["stage"],
                    "attempts": j["attempts"],
                    "models": list(dict.fromkeys(j["models"])),
                    "rounds": j["rounds"][-4:],
                    "triages": j["triages"][-3:],
                    "sandbox": j["rejections"][-2:],
                    "lint_left": lint[:3],
                    "failure_tail": (j.get("failure") or "")[-300:],
                }
            )
    plan = [_moment(p, {}) for p in facts["plan"] if p.get("event") != "plan.proposed"]
    body = {
        "headline": facts["headline"],
        "models": facts["models"],
        "jobs_by_name": {k: dict(v) for k, v in groups.items()},
        "jobs_needing_attention": notable,
        "management_plan": plan[:30],
    }
    if context:
        body = {"context": context, **body}
    while len(text := json.dumps(body, default=str)) > limit and body["jobs_needing_attention"]:
        body["jobs_needing_attention"].pop()  # keep the earliest; the headline says the rest
    return text[:limit]


def narrate(
    client: ModelClient,
    facts: Report,
    model: str = SMART_MODEL,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    prompt = _NARRATIVE_PROMPT + _brief(facts, context=context) + _NARRATIVE_REMINDER
    msgs: list[ChatMessage] = [{"role": "user", "content": prompt}]
    out = acting(client, Role.REPORTER).chat(model, msgs, max_tokens=1200, temperature=0.2)
    text = strip_thinking(out.text)
    start, end = text.find("{"), text.rfind("}")
    raw = json.loads(text[start : end + 1]) if start != -1 and end > start else None
    if not isinstance(raw, dict) or not isinstance(raw.get("summary"), str):
        raise ValueError("the narrative was not the JSON asked for")
    lists = {
        k: [str(x) for x in raw.get(k, []) if str(x).strip()][:6]
        for k in ("went_well", "went_wrong", "next")
    }
    return {"summary": raw["summary"].strip(), **lists, "model": model}


# --- the report --------------------------------------------------------------------------------


def build(
    store: Store | None,
    log: EventLog,
    since: float,
    until: float | None = None,
    title: str = "Run report",
    client: ModelClient | None = None,
    model: str = SMART_MODEL,
    context: dict[str, Any] | None = None,
) -> Report:
    until = until if until is not None else time.time()
    facts = collect(read_since(log.path, since), store, since, until)
    report: Report = {
        "id": _new_id(until),
        "title": title,
        "created": time.time(),
        **facts,
        **({"context": context} if context else {}),
        "narrative": None,
        "narrative_error": None,
    }
    if client is not None:
        try:
            report["narrative"] = narrate(client, facts, model, context)
        except Exception as exc:  # a report without a story beats no report
            report["narrative_error"] = f"{type(exc).__name__}: {exc}"[:300]
    return report


def _new_id(at: float) -> str:
    return "run-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(at))


def save(report: Report, reports_dir: Path, log: EventLog | None = None) -> Path:
    reports_dir.mkdir(parents=True, exist_ok=True)
    rid = report["id"]
    n = 1
    while (reports_dir / f"{rid}.json").exists():  # same second: add a suffix
        n += 1
        rid = f"{report['id']}-{n}"
    report["id"] = rid
    path = check_path(Role.REPORTER, reports_dir, f"{rid}.json", write=True)
    path.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    md = check_path(Role.REPORTER, reports_dir, f"{rid}.md", write=True)
    md.write_text(markdown(report), encoding="utf-8")
    if log is not None:
        log.emit("report.written", agent="reporter", report=rid, title=report["title"])
    return path


def list_reports(reports_dir: Path) -> list[dict[str, Any]]:
    out = []
    for p in sorted(reports_dir.glob("run-*.json"), reverse=True):
        try:
            r = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({k: r.get(k) for k in ("id", "title", "created", "headline")})
    return out


def load(reports_dir: Path, rid: str) -> Report | None:
    if not REPORT_ID.match(rid):
        return None
    p = reports_dir / f"{rid}.json"
    if not p.exists():
        return None
    data: Report = json.loads(p.read_text(encoding="utf-8"))
    return data


def markdown(r: Report) -> str:
    h = r["headline"]
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["since"]))
    out = [f"# {r['title']}", "", f"{when}, {h['active_s']:.0f} s of activity", ""]
    out += [
        f"- Jobs: {h['jobs']} ({h['done']} done, {h['failed']} failed, {h['other']} other)",
        f"- Workers: {h['workers']}",
        f"- Local model calls: {h['model_calls']} ({h['tokens']} tokens out)",
        f"- Claude calls: {h['claude_calls']}",
        f"- GPU pauses: {h['gpu_pauses']}",
        "",
    ]
    n = r.get("narrative")
    if n:
        out += ["## Summary", "", n["summary"], ""]
        for key, head in (
            ("went_well", "What went well"),
            ("went_wrong", "What went wrong"),
            ("next", "What to do next"),
        ):
            if n.get(key):
                out += [f"## {head}", "", *[f"- {x}" for x in n[key]], ""]
        out += [f"*Narrative by {n['model']}, from the facts below.*", ""]
    elif r.get("narrative_error"):
        out += [f"*No narrative: {r['narrative_error']}*", ""]
    ad = r.get("art_direction")
    if ad:
        out += [
            "## Art direction",
            "",
            ad["goal"],
            "",
            "| Slot | Adopted | Reviewer's notes |",
            "|---|---|---|",
        ]
        for slot, rounds in ad["adopted"].items():
            got = f"round {', '.join(map(str, rounds))}" if rounds else "no"
            out.append(f"| {slot} | {got} | {'; '.join(ad['notes'].get(slot, []))} |")
        out.append("")
    if r["plan"]:
        out += ["## Management's plan", ""]
        out += [f"- {_moment(p, {})}" for p in r["plan"]] + [""]
    out += [
        "## Jobs",
        "",
        "| Job | Result | Attempts | Models | Rounds | Time |",
        "|---|---|---|---|---|---|",
    ]
    for j in r["jobs"]:
        rounds = "; ".join(
            x["tests"] + (f", lint {x['lint']}" if "lint" in x else "") for x in j["rounds"]
        )
        used = ", ".join(dict.fromkeys(j["models"]))
        out.append(
            f"| {j['name']} | {j['stage']} | {j['attempts']} | {used}"
            f" | {rounds} | {j.get('duration_s', '?')} s |"
        )
    out.append("")
    for j in r["jobs"]:
        extra = [f"- triage: {t}" for t in j["triages"]]
        extra += [f"- sandbox: {x}" for x in j["rejections"]]
        extra += [f"- asked: {q}" for q in j["questions"]]
        if j.get("lint_issues"):
            extra += [f"- lint left: {x}" for x in j["lint_issues"][:8]]
        if j.get("failure"):
            extra += ["- last failing test output:", "", "```", j["failure"].strip(), "```"]
        if extra:
            out += [f"### {j['name']}", "", *extra, ""]
    out += ["## Models", "", "| Model | Calls | Tokens out | Seconds |", "|---|---|---|---|"]
    out += [
        f"| {m['model']} | {m['calls']} | {m['tokens']} | {m['seconds']:.0f} |" for m in r["models"]
    ]
    return "\n".join(out) + "\n"
