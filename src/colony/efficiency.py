"""The efficiency agent: always on, it measures how smoothly work flows and says when not.

Every tick it reads the recent log and computes, per stage, how fast and how often things
fail: model calls, builds, tests, the planning gate, whole jobs. Rules turn bad numbers into
alerts while a run is still going (not afterwards, in a report), and alerts go to management
and to the resolver. The latest snapshot is kept for the dashboard.

Code, not a model: counting is free, so it can run nonstop.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from statistics import mean
from typing import Any

from colony.failures import classify
from colony.logs import Event, EventLog, read_since
from colony.schemas import Message, Role
from colony.store import Store

WINDOW_S = 1800.0
REALERT_S = 900.0


@dataclass(frozen=True)
class Rule:
    name: str
    what: str
    min_n: int  # don't judge on fewer samples than this
    limit: float


RULES = (
    Rule("job_failures", "share of jobs that failed", 4, 0.5),
    Rule("gate_rejections", "share of management's proposals the gate rejected", 5, 0.6),
    Rule("cut_off_replies", "share of executor replies cut off by the token limit", 5, 0.2),
    Rule("test_failures", "share of test runs that failed", 6, 0.6),
    # one code job among pictures spent 80 of 220 s swapping models, and no one noticed
    Rule("model_loading", "share of model time spent on loading models", 10, 0.3),
)


def _rate(bad: int, n: int) -> float | None:
    return round(bad / n, 2) if n else None


def snapshot(
    events: list[Event], now: float, window_s: float = WINDOW_S, trials: list[Event] | None = None
) -> dict[str, Any]:
    """`trials`: what went on in the tests Colony runs on itself. Only the time their model calls
    took counts: that a trial fails says nothing about the work."""
    ev = [e for e in events if now - float(e.get("ts", 0)) <= window_s]
    by = Counter(str(e.get("event")) for e in ev)
    calls = [e for e in ev if e.get("event") == "model.call"]
    every = calls + [e for e in trials or [] if e.get("event") == "model.call"]
    per_model: dict[str, list[float]] = {}
    for c in every:
        per_model.setdefault(str(c.get("model")), []).append(float(c.get("latency_ms", 0)) / 1000)
    exec_calls = sum(1 for c in calls if c.get("agent") == "executor")
    tests = [e for e in ev if e.get("event") == "test.run"]
    test_bad = sum(1 for t in tests if t.get("failed") or t.get("errors") or t.get("timed_out"))
    finished = [e for e in ev if e.get("event") == "worker.finished"]
    jobs_bad = sum(1 for f in finished if f.get("stage") != "done")
    walls = [
        float(e["wall_ms"]) / 1000
        for e in ev
        if e.get("event") == "job.finished" and "wall_ms" in e
    ]
    proposed, rejected = by["plan.proposed"], by["plan.rejected"]
    # by rule: failed tests were once blamed on the token limit, the top cause of something else
    causes: dict[str, Counter[str]] = {
        "gate_rejections": Counter(
            classify(str(e.get("reason", "")))[1] for e in ev if e.get("event") == "plan.rejected"
        ),
        "test_failures": Counter(classify(str(e["detail"]))[1] for e in tests if e.get("detail")),
    }
    total_ms = sum(float(c.get("latency_ms", 0)) for c in every)
    load_ms = sum(float(c.get("load_ms", 0)) for c in every)
    rates = {
        "job_failures": (_rate(jobs_bad, len(finished)), len(finished)),
        "gate_rejections": (_rate(rejected, proposed), proposed),
        "cut_off_replies": (_rate(by["budget.raised"], exec_calls), exec_calls),
        "test_failures": (_rate(test_bad, len(tests)), len(tests)),
        "model_loading": (round(load_ms / total_ms, 2) if total_ms else None, len(every)),
    }
    return {
        "ts": now,
        "window_min": round(window_s / 60),
        "jobs": {
            "done": len(finished) - jobs_bad,
            "failed": jobs_bad,
            "mean_s": round(mean(walls), 1) if walls else None,
            "per_hour": round((len(finished) - jobs_bad) * 3600 / window_s, 1),
        },
        "models": {
            m: {"calls": len(v), "mean_s": round(mean(v), 1), "total_min": round(sum(v) / 60, 1)}
            for m, v in sorted(per_model.items())
        },
        "rates": {k: v for k, (v, _) in rates.items()},
        "samples": {k: n for k, (_, n) in rates.items()},
        "top_causes": {k: c.most_common(1)[0][0] for k, c in causes.items() if c},
        "plan": {
            "proposed": proposed,
            "accepted": by["plan.accepted"],
            "adopted": by["plan.adopted"],
        },
    }


def alerts(snap: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for r in RULES:
        rate, n = snap["rates"].get(r.name), snap["samples"].get(r.name, 0)
        if rate is not None and n >= r.min_n and rate > r.limit:
            cause = snap["top_causes"].get(r.name)
            out.append(
                {
                    "rule": r.name,
                    "rate": rate,
                    "n": n,
                    "text": f"{r.what} is {rate:.0%} over the last {snap['window_min']} min "
                    f"({n} samples, limit {r.limit:.0%})"
                    + (f"; top cause: {cause}" if cause else ""),
                }
            )
    return out


@dataclass
class Efficiency:
    store: Store
    log: EventLog
    window_s: float = WINDOW_S
    trials: Path | None = None  # the log of the tests Colony runs on itself: most of its calls
    _logged: dict[str, Any] = field(default_factory=dict)

    def tick(self, now: float) -> dict[str, Any]:
        since = now - self.window_s
        trials = read_since(self.trials, since) if self.trials else []
        snap = snapshot(read_since(self.log.path, since), now, self.window_s, trials)
        snap["alerts"] = alerts(snap)
        self.store.kv_set("efficiency:latest", json.dumps(snap))
        numbers = {k: snap[k] for k in ("rates", "jobs", "plan")}
        if numbers != self._logged:  # the same numbers every minute only fill the log
            self._logged = numbers
            self.log.emit("efficiency.snapshot", agent="efficiency", **numbers)
        for a in snap["alerts"]:
            # Kept in the store, as a restart mustn't repeat it. The same numbers are the same
            # events: with nothing new, five drafts were reported nine times.
            key = f"efficiency:alerted:{a['rule']}"
            last = json.loads(self.store.kv_get(key) or '{"ts": 0, "text": ""}')
            if now - last["ts"] < REALERT_S or a["text"] == last["text"]:
                continue
            self.store.kv_set(key, json.dumps({"ts": now, "text": a["text"]}))
            self.log.emit("efficiency.alert", level="warn", agent="efficiency", **a)
            for to in (Role.MANAGER, Role.LOG_REVIEWER):
                self.store.post(Message(kind="note", sender=Role.EFFICIENCY, recipient=to, body=a))
        return snap


def latest(store: Store) -> dict[str, Any] | None:
    raw = store.kv_get("efficiency:latest")
    return json.loads(raw) if raw else None
