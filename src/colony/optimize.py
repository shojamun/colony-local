"""Idle-time optimization: when Colony has nothing to do, the efficiency agent experiments.

Once Colony has been idle for an hour (no jobs, no plan, the GPU free), or no experiment has
run for six hours, the improvement loop runs one **trial**: a few recent real jobs that
Colony once finished, rebuilt and tested again under one setting. The first trial measures
what Colony uses now (the baseline). Each later trial changes exactly one setting from it
(another model, thinking on, a smaller context), so any gain has one known cause.

A trial that passes at least as many jobs as the baseline, in clearly less time, or passes
more jobs in about the same time, is a **finding**: logged, sent to management and the
resolver, and shown in the dashboard's History tab. Findings are not applied here: changing
the system's settings is the system tier's job, through a PR.

Three jobs are enough to spot a promising setting, not to trust it. So once every setting has
had its trial, the findings (and the baseline) are measured on more jobs, a trial at a time,
until each rests on `CONFIRM_N`. Those are other jobs, never the same ones again: workers run
at temperature 0, so a repeated job says nothing new. A finding that holds up is marked
confirmed; one that doesn't is dropped.

Trials run outside the queue (their own scratch store and log), so they never look like
real work to the rest of Colony, and every model call still waits while Colony is paused
or a game has the GPU. Every setting is measured again after a week, and the jobs used
are refreshed then too.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from statistics import median
from typing import Any

from colony.agents import JobSpec
from colony.config import fingerprint
from colony.jobs import JobInput, job_from_task
from colony.logs import EventLog
from colony.models import SMART_MODEL, WORKER_MODEL
from colony.schemas import Message, Role, TaskSpec
from colony.store import Store, TaskRecord

IDLE_S = 3600.0  # idle this long before experimenting
EVERY_S = 6 * 3600.0  # ...or experiment at least this often, even while the art work goes on
REMEASURE_S = 7 * 86400.0  # numbers older than this are measured again
REWRITTEN_S = 86400.0  # ...or than this, if the code that builds the jobs has changed since
CODE = ("agents", "pipeline", "manager", "coding", "sandbox", "playbooks")
BENCH_N = 3  # real jobs per trial
CONFIRM_N = 12  # jobs a finding must hold up on
MIN_CONFIRM = 10  # with fewer finished jobs than this to use, it stays unconfirmed
PER_KIND = 3  # of those jobs, at most this many of one kind of work
FASTER = 0.85  # "clearly faster": at most 85% of the baseline's time
SAME_TIME = 1.1  # "about the same time": at most 110%
KEEP = 30

BENCH_KEY = "optimize:bench"
TRIALS_KEY = "optimize:trials"
FINDINGS_KEY = "optimize:findings"
LAST_KEY = "optimize:last"


@dataclass(frozen=True)
class Config:
    """One way to run the workers. `model` None means each job's own model."""

    model: str | None = None
    think: bool = False
    num_ctx: int = 8192

    @property
    def key(self) -> str:
        return f"{self.model or 'own'}|think={'on' if self.think else 'off'}|ctx={self.num_ctx}"

    @property
    def label(self) -> str:
        if self == BASELINE:
            return "what Colony uses now"
        parts = []
        if self.model:
            parts.append(f"every job on {self.model}")
        if self.think != BASELINE.think:
            parts.append("thinking " + ("on" if self.think else "off"))
        if self.num_ctx != BASELINE.num_ctx:
            parts.append(f"context {self.num_ctx}")
        return ", ".join(parts)


BASELINE = Config()


def candidates(models: list[str]) -> list[Config]:
    """The baseline with one setting changed each."""
    out = [Config(think=True), Config(num_ctx=4096)]
    out += [Config(model=m) for m in models]
    return out


@dataclass(frozen=True)
class Outcome:
    """One job rebuilt under one setting."""

    job: str
    passed: bool
    wall_s: float
    tokens: int
    rounds: int


# (the job, the setting, the model the job asked for) -> how it went
Run = Callable[[JobSpec, Config, str], Outcome]


def model_now(task: TaskSpec) -> str:
    """The model Colony would start this job on today. A finished job that asked for a model
    asked for the smart one of its day, which may have been replaced since."""
    return SMART_MODEL if JobInput.model_validate(task.inputs["job"]).model else WORKER_MODEL


def _kind(title: str) -> str:
    """'job: art palette r3' -> 'art palette': one bench job per kind of work."""
    return re.sub(r"\s+r\d+$", "", title.removeprefix("job: "))


def choose_bench(store: Store, n: int = BENCH_N) -> list[TaskRecord]:
    """The latest jobs Colony finished successfully, one per kind of work."""
    out: list[TaskRecord] = []
    kinds: set[str] = set()
    for rec in store.recent_done("job: ", 300):
        if not (rec.result and rec.result.ok) or _kind(rec.spec.title) in kinds:
            continue
        kinds.add(_kind(rec.spec.title))
        out.append(rec)
        if len(out) == n:
            break
    return out


def choose_more(store: Store, bench: list[str], n: int) -> list[str]:
    """Up to `n` more finished jobs to confirm findings on, newest first, so they look like
    the work Colony does now, with no kind of work taking over."""
    kinds = Counter(_kind(r.spec.title) for r in map(store.get, bench) if r)
    out: list[str] = []
    for rec in store.recent_done("job: ", 300):
        kind = _kind(rec.spec.title)
        if len(out) == n:
            break
        if rec.id in bench or not (rec.result and rec.result.ok) or kinds[kind] >= PER_KIND:
            continue
        kinds[kind] += 1
        out.append(rec.id)
    return out


def summarize(outcomes: list[Outcome]) -> dict[str, Any]:
    return {
        "passed": sum(o.passed for o in outcomes),
        "jobs": len(outcomes),
        "wall_s": round(sum(o.wall_s for o in outcomes), 1),
        "median_s": round(median(o.wall_s for o in outcomes), 1) if outcomes else 0.0,
        "tokens": sum(o.tokens for o in outcomes),
    }


def compare(base: dict[str, Any], cand: dict[str, Any]) -> str | None:
    """What makes `cand` better than `base`, in words with the numbers, or None."""
    if not base["wall_s"] or cand["jobs"] != base["jobs"]:
        return None
    ratio = cand["wall_s"] / base["wall_s"]
    numbers = (
        f"passed {cand['passed']}/{cand['jobs']} jobs vs {base['passed']}/{base['jobs']}, "
        f"{cand['wall_s'] / 60:.1f} min vs {base['wall_s'] / 60:.1f} min ({ratio - 1:+.0%})"
    )
    if cand["passed"] >= base["passed"] and ratio <= FASTER:
        return f"faster at the same quality: {numbers}"
    if cand["passed"] > base["passed"] and ratio <= SAME_TIME:
        return f"better quality in about the same time: {numbers}"
    return None


@dataclass
class Optimizer:
    store: Store
    log: EventLog
    run: Run
    models: Callable[[], list[str]]  # the models installed now
    idle_s: float = IDLE_S
    every_s: float = EVERY_S
    code: str = field(default_factory=lambda: fingerprint(CODE))  # as it is running
    label: str = "experimenting with settings to find something faster"

    def _get(self, key: str, default: Any) -> Any:
        raw = self.store.kv_get(key)
        try:
            return json.loads(raw) if raw else default
        except ValueError:
            return default

    def _switched(self) -> bool:
        """Whether Colony's own models changed since the bench was chosen."""
        return bool(self._get(BENCH_KEY, {}).get("uses") != [WORKER_MODEL, SMART_MODEL])

    def trials(self) -> dict[str, dict[str, Any]]:
        return {} if self._switched() else dict(self._get(TRIALS_KEY, {}))

    def bench(self, now: float) -> dict[str, Any]:
        """The jobs every trial uses; chosen again (and every number with it) after a week or
        a model switch."""
        b = self._get(BENCH_KEY, {})
        switched = self._switched()
        age = now - float(b.get("ts", 0))
        stale = age >= REMEASURE_S or (age >= REWRITTEN_S and b.get("code") != self.code)
        if not switched and b.get("jobs") and not stale:
            return dict(b)
        b_code = b.get("code")
        recs = choose_bench(self.store)
        b = {
            "ts": now,
            "jobs": [r.id for r in recs],
            "names": [r.spec.title for r in recs],
            "models": sorted({model_now(r.spec) for r in recs}),
            "uses": [WORKER_MODEL, SMART_MODEL],
            "code": self.code,
        }
        self.store.kv_set(BENCH_KEY, json.dumps(b))
        self.store.kv_set(TRIALS_KEY, "{}")  # numbers from other jobs don't compare
        # they beat models Colony no longer uses, or were measured on other code
        if switched or b_code != self.code:
            self.store.kv_set(FINDINGS_KEY, "[]")
        return b

    def next_config(self, now: float) -> Config | None:
        """The baseline if it needs measuring, else the setting measured longest ago (never
        measured first); None when every number is fresh."""
        trials = self.trials()

        def age(c: Config) -> float:
            return now - float(trials.get(c.key, {}).get("ts", -1e18))

        if age(BASELINE) >= REMEASURE_S:
            return BASELINE
        if not any(Outcome(**o).passed for o in trials[BASELINE.key]["outcomes"]):
            return None  # these jobs don't fit today's code: no setting can be compared on them
        own = self._get(BENCH_KEY, {}).get("models", [])
        # a model every bench job already starts on is the baseline again: skip it
        others = [m for m in self.models() if own != [m]]
        stale = [c for c in candidates(others) if age(c) >= REMEASURE_S]
        return max(stale, key=age) if stale else self._to_confirm(trials)

    def _to_confirm(self, trials: dict[str, dict[str, Any]]) -> Config | None:
        """The baseline or an unconfirmed finding, whichever was measured on the fewest jobs;
        None when each was measured on all there are."""
        installed = {c.key for c in candidates(self.models())}
        keys = [
            f["key"]
            for f in self._get(FINDINGS_KEY, [])
            if not f.get("confirmed") and f["key"] in trials and f["key"] in installed
        ]
        if not keys:
            return None
        total = len(self._all_jobs())
        short = [k for k in (BASELINE.key, *keys) if trials[k]["jobs"] < total]
        if not short:
            return None
        return Config(**trials[min(short, key=lambda k: trials[k]["jobs"])]["setting"])

    def _all_jobs(self) -> list[str]:
        """The bench jobs, then the extra ones findings are confirmed on (chosen once)."""
        b = self._get(BENCH_KEY, {})
        if "more" not in b:
            b["more"] = choose_more(self.store, b["jobs"], CONFIRM_N - len(b["jobs"]))
            self.store.kv_set(BENCH_KEY, json.dumps(b))
        return [*b["jobs"], *b["more"]]

    def due(self, now: float, idle_since: float) -> bool:
        last = self._get(LAST_KEY, None)
        if last is None:  # the six hours count from the first check, not from never
            self.store.kv_set(LAST_KEY, json.dumps(now))
            last = now
        if now - idle_since < self.idle_s and now - float(last) < self.every_s:
            return False
        return self.next_config(now) is not None

    def trial(self, now: float) -> str:
        """Measure the next setting on the bench jobs. Says what it did."""
        bench = self.bench(now)
        cfg = self.next_config(now)
        if cfg is None:
            return "every setting was measured this week"
        # a setting with fresh numbers is only measured again to confirm: on the next jobs
        old = self.trials().get(cfg.key, {})
        fresh = bool(old) and now - float(old["ts"]) < REMEASURE_S
        before = [Outcome(**o) for o in old["outcomes"]] if fresh else []
        ids = self._all_jobs()[len(before) :][:BENCH_N] if fresh else bench["jobs"]
        jobs = [r for r in map(self.store.get, ids) if r is not None]
        if not jobs:
            return "no finished jobs to measure with yet"
        self.log.emit(
            "optimize.started",
            agent="efficiency",
            setting=cfg.label,
            jobs=[r.spec.title for r in jobs],
        )
        outcomes = list(before)
        for rec in jobs:
            outcomes.append(self.run(job_from_task(rec.spec), cfg, model_now(rec.spec)))
        done = self.store.clock()
        result = {
            # when its first jobs ran: all of its numbers are measured again a week after that
            "ts": old["ts"] if fresh else done,
            "setting": asdict(cfg),
            "label": cfg.label,
            **summarize(outcomes),
            "outcomes": [asdict(o) for o in outcomes],
        }
        trials = self.trials()
        trials[cfg.key] = result
        self.store.kv_set(TRIALS_KEY, json.dumps(trials))
        self.store.kv_set(LAST_KEY, json.dumps(done))
        self.log.emit(
            "optimize.finished",
            agent="efficiency",
            setting=cfg.label,
            **{k: result[k] for k in ("passed", "jobs", "wall_s", "tokens")},
        )
        if fresh:
            self._settle(trials, done)
        else:
            base = trials.get(BASELINE.key)
            better = compare(base, result) if base and cfg != BASELINE else None
            if better:
                self._found(cfg, better, done, len(outcomes))
        return f"measured {cfg.label}: {result['passed']}/{result['jobs']} passed"

    def _settle(self, trials: dict[str, dict[str, Any]], ts: float) -> None:
        """Confirm or drop each finding measured, like the baseline, on every job there is."""
        total = len(self._all_jobs())
        base = trials[BASELINE.key]
        if base["jobs"] < total:
            return
        for f in self._get(FINDINGS_KEY, []):
            t = trials.get(f["key"])
            if f.get("confirmed") or not t or t["jobs"] < total:
                continue
            cfg = Config(**t["setting"])
            if better := compare(base, t):
                self._found(cfg, better, ts, total)
                continue
            left = [x for x in self._get(FINDINGS_KEY, []) if x["key"] != f["key"]]
            self.store.kv_set(FINDINGS_KEY, json.dumps(left))
            self.log.emit(
                "optimize.dropped",
                agent="efficiency",
                setting=cfg.label,
                reason=f"it didn't hold up on {total} jobs",
                **{k: t[k] for k in ("passed", "jobs", "wall_s")},
            )

    def _found(self, cfg: Config, why: str, ts: float, jobs: int) -> None:
        finding: dict[str, Any] = {
            "ts": ts,
            "setting": cfg.label,
            "key": cfg.key,
            "why": why,
            "jobs": jobs,
            "confirmed": jobs >= MIN_CONFIRM,
        }
        found = [f for f in self._get(FINDINGS_KEY, []) if f.get("key") != cfg.key]
        self.store.kv_set(FINDINGS_KEY, json.dumps([finding, *found][:KEEP]))
        self.log.emit("optimize.finding", level="warn", agent="efficiency", **finding)
        kind = "confirmed" if finding["confirmed"] else "found"
        body = {"text": f"Optimization {kind}: {cfg.label} is {why}", **finding}
        for to in (Role.MANAGER, Role.LOG_REVIEWER):
            self.store.post(Message(kind="note", sender=Role.EFFICIENCY, recipient=to, body=body))


def summary(store: Store) -> dict[str, Any]:
    """For the History tab: findings, and every setting's latest numbers."""

    def get(key: str, default: Any) -> Any:
        raw = store.kv_get(key)
        try:
            return json.loads(raw) if raw else default
        except ValueError:
            return default

    trials = get(TRIALS_KEY, {})
    rows = sorted(trials.values(), key=lambda t: (t.get("label") != BASELINE.label, -t["ts"]))
    return {
        "bench": get(BENCH_KEY, {}).get("names", []),
        "findings": get(FINDINGS_KEY, []),
        "trials": [
            {k: t.get(k) for k in ("label", "ts", "passed", "jobs", "wall_s")} for t in rows
        ],
    }
