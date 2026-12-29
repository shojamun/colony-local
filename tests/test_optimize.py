"""Idle-time optimization: real jobs rebuilt under one changed setting, compared honestly."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from colony import optimize
from colony.agents import JobSpec
from colony.api import create_app
from colony.budget import ClaudeBudget
from colony.improve import Improver
from colony.jobs import JobInput
from colony.logs import EventLog, read_events
from colony.models import SMART_MODEL
from colony.optimize import BASELINE, Config, Optimizer, Outcome
from colony.schemas import Result, Role
from colony.store import Store

HOUR = 3600.0


def finish(store: Store, name: str, ok: bool = True, model: str | None = SMART_MODEL) -> str:
    job = JobInput(name=name, module="m", spec="do it", tests="def test(): pass", model=model)
    task_id = store.enqueue(job.to_task())
    assert store.claim(Role.MANAGER, "w")
    store.complete(task_id, "w", Result(task_id=task_id, ok=ok))
    return task_id


class Bench:
    """A fake trial runner: each setting takes a set time per job and passes some jobs."""

    def __init__(self, secs: dict[str, float], passes: dict[str, int] | None = None) -> None:
        self.secs, self.passes, self.calls = secs, passes or {}, []

    def __call__(self, job: JobSpec, cfg: Config, own: str) -> Outcome:
        self.calls.append((job.name, cfg.key, own))
        done = sum(1 for n, k, _ in self.calls if k == cfg.key)
        passed = done <= self.passes.get(cfg.key, 99)
        return Outcome(job.name, passed, self.secs.get(cfg.key, 100.0), 500, 1)


def make(store: Store, log: EventLog, run: Bench, models: list[str] | None = None) -> Optimizer:
    return Optimizer(store, log, run, lambda: models or [])


def test_the_bench_is_recent_successful_jobs_one_per_kind(store: Store, clock) -> None:
    finish(store, "art palette r1")
    clock.advance(1)
    finish(store, "art idle r2", ok=False)  # never finished: no bar to measure against
    clock.advance(1)
    finish(store, "art palette r3")  # a second palette job: same kind of work
    clock.advance(1)
    newest = finish(store, "art decor r1")
    picked = optimize.choose_bench(store)
    assert [r.spec.title for r in picked] == ["job: art decor r1", "job: art palette r3"]
    assert picked[0].id == newest


def test_first_the_baseline_then_one_change_at_a_time(store: Store, log: EventLog) -> None:
    finish(store, "art palette r1")
    finish(store, "art decor r1")
    run = Bench({})
    opt = make(store, log, run, models=[SMART_MODEL, "qwen3:8b"])
    assert opt.trial(store.clock()).startswith("measured what Colony uses now: 2/2")
    assert {k for _, k, _ in run.calls} == {BASELINE.key}
    assert {own for _, _, own in run.calls} == {SMART_MODEL}  # each job on its own model
    seen = set()
    while (cfg := opt.next_config(store.clock())) is not None:
        opt.trial(store.clock())
        seen.add(cfg.label)
    # every bench job already starts on the smart model: "every job on" it is the baseline again
    assert seen == {"thinking on", "context 4096", "every job on qwen3:8b"}
    assert opt.trial(store.clock()) == "every setting was measured this week"


def test_after_a_model_switch_everything_is_measured_against_the_new_model(
    store: Store, log: EventLog, monkeypatch
) -> None:
    finish(store, "art palette r1", model="old-model")  # queued before the switch
    monkeypatch.setattr(optimize, "SMART_MODEL", "old-model")
    run = Bench({"own|think=off|ctx=4096": 50.0})
    opt = make(store, log, run)
    while opt.next_config(store.clock()) is not None:
        opt.trial(store.clock())
    assert optimize.summary(store)["findings"]
    run.calls.clear()
    monkeypatch.setattr(optimize, "SMART_MODEL", "new-model")
    assert opt.next_config(store.clock()) == BASELINE  # due at once, not in a week
    opt.trial(store.clock())
    assert run.calls == [("art palette r1", BASELINE.key, "new-model")]
    s = optimize.summary(store)
    assert s["findings"] == [] and len(s["trials"]) == 1


def test_a_clearly_faster_setting_at_the_same_quality_is_a_finding(
    store: Store, log: EventLog
) -> None:
    finish(store, "art palette r1")
    finish(store, "art decor r1")
    eight = Config(model="qwen3:8b").key
    ctx = Config(num_ctx=4096).key
    run = Bench({BASELINE.key: 100, eight: 60, ctx: 90}, passes={Config(think=True).key: 1})
    opt = make(store, log, run, models=["qwen3:8b"])
    while opt.next_config(store.clock()) is not None:
        opt.trial(store.clock())
    found = optimize.summary(store)["findings"]
    # 8b: 40% faster, same passes -> found. ctx 4096: only 10% faster -> noise, not a finding.
    # thinking on: lost a job -> not a finding however fast
    assert [f["setting"] for f in found] == ["every job on qwen3:8b"]
    assert "passed 2/2 jobs vs 2/2, 2.0 min vs 3.3 min (-40%)" in found[0]["why"]
    inbox = store.inbox(Role.MANAGER)
    assert any("Optimization found" in str(m.body) for m in inbox)
    assert any(e["event"] == "optimize.finding" for e in read_events(log.path)[0])


def many_jobs(store: Store, clock, n: int = 4) -> None:
    for r in range(n):
        for slot in ("palette", "idle", "props", "decor"):
            finish(store, f"art {slot} r{r}")
            clock.advance(1)


def run_all(opt: Optimizer, store: Store) -> None:
    for _ in range(50):
        if opt.next_config(store.clock()) is None:
            return
        opt.trial(store.clock())
    raise AssertionError("the optimizer never finishes")


def test_a_finding_is_confirmed_on_other_jobs_before_the_optimizer_rests(
    store: Store, log: EventLog, clock
) -> None:
    many_jobs(store, clock)
    ctx = Config(num_ctx=4096).key
    run = Bench({ctx: 50})
    opt = make(store, log, run)
    run_all(opt, store)
    (found,) = optimize.summary(store)["findings"]
    assert found["confirmed"] and found["jobs"] == optimize.CONFIRM_N
    assert f"{optimize.CONFIRM_N}/{optimize.CONFIRM_N} jobs" in found["why"]
    tried = {k: [n for n, key, _ in run.calls if key == k] for k in (BASELINE.key, ctx)}
    assert tried[ctx] == tried[BASELINE.key]  # the same jobs, so the numbers compare
    assert len(set(tried[ctx])) == optimize.CONFIRM_N  # a repeated job answers the same
    # a setting that wasn't promising costs no more than its first trial
    assert sum(k == Config(think=True).key for _, k, _ in run.calls) == optimize.BENCH_N


def test_a_finding_that_does_not_hold_up_is_dropped(store: Store, log: EventLog, clock) -> None:
    many_jobs(store, clock)
    ctx = Config(num_ctx=4096).key
    # fast, and as good on the first three jobs; then it fails every other one
    opt = make(store, log, Bench({ctx: 50}, passes={ctx: 3}))
    run_all(opt, store)
    assert optimize.summary(store)["findings"] == []
    dropped = [e for e in read_events(log.path)[0] if e["event"] == "optimize.dropped"]
    assert [e["setting"] for e in dropped] == ["context 4096"]


def test_too_few_jobs_leave_a_finding_unconfirmed(store: Store, log: EventLog, clock) -> None:
    many_jobs(store, clock, n=1)
    opt = make(store, log, Bench({Config(num_ctx=4096).key: 50}))
    run_all(opt, store)
    (found,) = optimize.summary(store)["findings"]
    assert not found["confirmed"] and found["jobs"] == 4


def test_compare_explains_its_numbers() -> None:
    base = {"passed": 2, "jobs": 3, "wall_s": 600.0}
    assert optimize.compare(base, {"passed": 3, "jobs": 3, "wall_s": 640.0}).startswith(
        "better quality in about the same time"
    )
    assert optimize.compare(base, {"passed": 3, "jobs": 3, "wall_s": 900.0}) is None  # slower
    assert optimize.compare(base, {"passed": 1, "jobs": 3, "wall_s": 60.0}) is None  # worse
    assert optimize.compare(base, {"passed": 2, "jobs": 2, "wall_s": 60.0}) is None  # other jobs


def test_due_after_an_hour_idle_or_six_hours_without_one(
    store: Store, log: EventLog, clock
) -> None:
    finish(store, "art palette r1")
    opt = make(store, log, Bench({}))
    now = store.clock()
    assert not opt.due(now, idle_since=now - HOUR + 1)  # never run, but not idle long enough
    opt.trial(now)
    clock.advance(10)
    assert opt.due(store.clock(), idle_since=store.clock() - HOUR)  # idle an hour
    assert not opt.due(store.clock(), idle_since=store.clock())  # busy, and ran just now
    clock.advance(6 * HOUR)
    assert opt.due(store.clock(), idle_since=store.clock())  # busy, but six hours since
    while opt.next_config(store.clock()) is not None:
        opt.trial(store.clock())
    assert not opt.due(store.clock(), idle_since=0)  # idle, but every number is fresh


def test_numbers_are_measured_again_after_a_week_on_fresh_jobs(
    store: Store, log: EventLog, clock
) -> None:
    finish(store, "art palette r1")
    opt = make(store, log, Bench({}))
    while opt.next_config(store.clock()) is not None:
        opt.trial(store.clock())
    clock.advance(8 * 86400)
    finish(store, "art decor r9")
    assert opt.next_config(store.clock()) == BASELINE
    opt.trial(store.clock())
    assert optimize.summary(store)["bench"] == ["job: art decor r9", "job: art palette r1"]
    assert [t["label"] for t in optimize.summary(store)["trials"]] == ["what Colony uses now"]


def test_the_loop_experiments_only_after_an_hour_idle(
    store: Store, log: EventLog, clock, tmp_path: Path
) -> None:
    finish(store, "art palette r1")
    runs: list[list[str] | None] = []
    run = Bench({})
    imp = Improver(
        store=store,
        log=log,
        home=tmp_path,
        gate=None,
        start=lambda slots, resume: runs.append(slots) or {},
        slots=["palette"],
        cooldown_s=0,
        side_jobs=[make(store, log, run)],
    )
    assert imp.step() == "improving palette"  # a job just finished: art first
    assert not run.calls
    clock.advance(HOUR)
    assert imp.step().startswith("measured what Colony uses now")
    assert len(runs) == 1


def test_history_shows_the_experiments(tmp_path: Path) -> None:
    store = Store(tmp_path / "c.db")
    finish(store, "art palette r1")
    log = EventLog(tmp_path / "logs" / "e.jsonl")
    make(store, log, Bench({})).trial(store.clock())
    with TestClient(create_app(store, ClaudeBudget(store), log)) as c:
        opt = c.get("/history").json()["optimize"]
    assert opt["bench"] == ["job: art palette r1"]
    assert opt["trials"][0]["label"] == "what Colony uses now"
    assert opt["findings"] == []


def test_numbers_from_other_code_do_not_count(store: Store, log: EventLog, clock) -> None:
    finish(store, "art palette r1")
    opt = make(store, log, Bench({}))
    opt.trial(store.clock())
    store.kv_set(optimize.FINDINGS_KEY, "[{}]")
    opt.code = "rewritten"
    opt.bench(store.clock())
    assert opt.trials()  # not at once: code can change many times a day
    clock.advance(optimize.REWRITTEN_S + 1)
    opt.bench(store.clock())
    assert not opt.trials() and store.kv_get(optimize.FINDINGS_KEY) == "[]"


def test_nothing_is_compared_on_jobs_that_fail_as_they_are(store: Store, log: EventLog) -> None:
    finish(store, "art palette r1")
    opt = make(store, log, Bench({}, passes={BASELINE.key: 0}))
    opt.trial(store.clock())
    assert opt.next_config(store.clock()) is None
