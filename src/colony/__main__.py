"""CLI.

colony serve              control plane (API, maintenance, log reviewer, GPU watch)
colony worker [--once]    claim jobs from the queue and run them under the manager
colony submit FILE|--toy  put jobs on the queue (FILE: one job object or a list, as JSON)
colony inbox              questions waiting for you
colony ask "..."           any request: the front desk gives it to the right teams
colony desk               the front desk: answers requests as they come in
colony direct             management directs the dashboard's art in rounds, then reports
colony read URL...        read web pages; --ask or --fields to get facts or a table out of them
colony research "..."      a researcher finds and reads pages itself, and answers with quotes
colony sites              the sites researchers may open; --allow or --remove one
colony report             write a detailed report of recent work (also shown in the dashboard)
colony pause [--for 2h]   every agent stops at its next safe point and waits (work is kept)
colony resume             carry on after a pause
colony direct --resume    carry on a stopped plan from its saved progress
colony improve            whenever nothing else is going on, Colony reviews and improves itself
colony up [--remote]      start everything (models, dashboard, improve) and keep it running
colony down               stop all of it, wherever it was started; work is saved
colony deep-review         the evidence for a deep review by Claude (docs/DEEP-REVIEW.md)
colony health / review    inspect
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
from dataclasses import asdict
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING

from colony import wiring
from colony.budget import BudgetConfig, ClaudeBudget
from colony.cli import DASHBOARD, parser
from colony.config import Settings
from colony.gpu import default_gate
from colony.health import health_report
from colony.logs import EventLog
from colony.reviewer import LogReviewer
from colony.store import Store

if TYPE_CHECKING:
    pass

STOP_KEY = "up:stop"  # when `colony down` was run


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # Windows console

    settings = Settings.from_env()
    store = Store(settings.db_path)
    log = EventLog(settings.log_path)
    budget = ClaudeBudget(store, BudgetConfig(weekly_calls=settings.claude_weekly_calls))
    reviewer = LogReviewer(log, store)

    if args.cmd == "serve":
        _serve(args, settings, store, log, budget, reviewer)
    elif args.cmd == "worker":
        return _worker(args, settings, store, log, budget)
    elif args.cmd == "submit":
        return _submit(args, store, log)
    elif args.cmd == "inbox":
        _inbox(store)
    elif args.cmd == "ask":
        return _ask(args, settings, store, log)
    elif args.cmd == "desk":
        from colony.frontdesk import LANES, serve

        lanes = [wiring.front_desk(settings, store, log, n + 1) for n in range(LANES)]
        closing = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: closing.set())
        serve(lanes, closing)
    elif args.cmd == "direct":
        return _direct(args, settings, store, log)
    elif args.cmd == "art":
        return _art(args, settings, store, log)
    elif args.cmd == "improve":
        return _improve(args, settings, store, log)
    elif args.cmd == "up":
        return _up(args, settings, log)
    elif args.cmd == "down":
        return _down(settings, store)
    elif args.cmd == "read":
        return _read(args, settings, store, log)
    elif args.cmd == "research":
        return _research(args, settings, store, log)
    elif args.cmd == "sites":
        return _sites(args, store)
    elif args.cmd == "report":
        return _report(args, settings, store, log)
    elif args.cmd in ("pause", "resume"):
        _pause(args, store, log)
    elif args.cmd == "deep-review":
        return _deep_review(args, store, log, budget)
    elif args.cmd == "eval":
        return _eval(args, settings, store, log)
    elif args.cmd == "health":
        print(json.dumps(health_report(store, budget), indent=2))
    elif args.cmd == "review":
        for f in reviewer.run_once():
            print(f"[{f.severity}] {f.rule}: {f.message}")
    return 0


def _serve(
    args: argparse.Namespace,
    settings: Settings,
    store: Store,
    log: EventLog,
    budget: ClaudeBudget,
    reviewer: LogReviewer,
) -> None:
    import uvicorn

    from colony import remote
    from colony.api import create_app

    gate = default_gate(store, log, settings.ollama_url)
    token = remote.load_token(settings.home) if args.remote else None
    host = "0.0.0.0" if args.remote else args.host
    if token:
        print(f"this PC: http://127.0.0.1:{args.port}/")
        # what goes to a file gets kept and copied, and the token opens everything
        shown = token if sys.stdout.isatty() else "<what is in the file remote_token>"
        for ip in remote.addresses():
            print(f"other devices, open once: http://{ip}:{args.port}/?token={shown}")
        print("Windows may ask to let Python through the firewall: allow Private networks.")
    app = create_app(
        store,
        budget,
        log,
        reviewer,
        maintenance_interval_s=args.tick,
        gate=gate,
        reports_dir=settings.home / "reports",
        art_dir=settings.home / "art",
        staff=wiring.staff(store, log, reviewer, settings),
        token=token,
    )
    # open live streams (the dashboard feed) would hold Ctrl+C forever: give them 3 s
    uvicorn.run(app, host=host, port=args.port, log_level="warning", timeout_graceful_shutdown=3)


def _inbox(store: Store) -> None:
    msgs = [m for m in store.inbox(None) if m.kind == "question"]
    if not msgs:
        print("Nothing waiting for you.")
    for m in msgs:
        b = m.body
        print(f"- {b.get('question') or b.get('job')}  ({b.get('why')})")
        if b.get("draft"):
            print(f"    draft answer: {b['draft']}")


def _pause(args: argparse.Namespace, store: Store, log: EventLog) -> None:
    from colony.progress import parse_duration, pause, paused, resume

    if args.cmd == "pause":
        for_s = parse_duration(args.for_) if args.for_ else None
        changed = pause(store, log, args.reason, for_s=for_s)
    else:
        changed = resume(store, log)
    state = "paused" if paused(store) else "running"
    print(f"colony is {state}" + ("" if changed else " (no change)"))
    if state == "paused":
        print("agents finish the step they are on, save, and wait; `colony resume` continues")


def _deep_review(
    args: argparse.Namespace, store: Store, log: EventLog, budget: ClaudeBudget
) -> int:
    from colony import deep

    src = Path(__file__).parent
    if args.submit:
        text = Path(args.submit).read_text(encoding="utf-8")
        if bad := deep.submit(store, log, budget, src, text):
            print("Nothing was posted:\n" + "\n".join(f"- {b}" for b in bad), file=sys.stderr)
            return 1
        print("Posted: the findings are on the Plans tab.")
        return 0
    ok = budget.check()
    if not ok.allowed:
        print(f"No review now: {ok.reason}")
        return 1
    print(deep.brief(store, log, src))
    return 0


def _slots(args: argparse.Namespace) -> list[str] | None:
    from colony.floor.art import SLOTS

    slots = [s.strip() for s in args.slots.split(",") if s.strip()]
    if bad := [s for s in slots if s not in SLOTS]:
        print(f"unknown slots {bad}; choose from {list(SLOTS)}", file=sys.stderr)
        return None
    return slots


def _finish_on_ctrl_c(stop: threading.Event, what: str) -> None:
    """Ctrl+C lets the work in hand end first; a second one doesn't."""

    def on_ctrl_c(_sig: int, _frame: FrameType | None) -> None:
        if stop.is_set():
            raise KeyboardInterrupt
        print(f"Stopping after the current {what}. Ctrl+C again to quit now.", file=sys.stderr)
        stop.set()

    signal.signal(signal.SIGINT, on_ctrl_c)


def _eval(args: argparse.Namespace, settings: Settings, store: Store, log: EventLog) -> int:
    """1 if anything got worse than the baseline."""
    from colony import scorecard as sc
    from colony.coach import advice_from

    groups = tuple(args.groups) or (sc.QUICK if args.quick else sc.GROUPS)
    if bad := set(groups) - set(sc.GROUPS):
        print(f"unknown groups {sorted(bad)}; choose from {list(sc.GROUPS)}", file=sys.stderr)
        return 2
    cases = sc.load(groups, only=args.only)
    if not cases:
        print(f"no case has {args.only!r} in its name", file=sys.stderr)
        return 2
    home = settings.home / "evals"
    gate = default_gate(store, log, settings.ollama_url)
    examiner = wiring.examiner(settings, store, gate, advice_from(store))
    baseline = sc.FOLDER / "baseline.json"
    then = sc.read(baseline)
    now = sc.run(examiner.once, cases, then, args.tries, lambda s: print(s, flush=True))
    sc.save(home / "last.json", now)
    print(f"\n{sc.table(now, then)}")
    worse = sc.broken(now, then)
    print("\nWorse than the baseline:\n" + "\n".join(f"- {w}" for w in worse) if worse else "")
    if args.save:
        sc.save(baseline, now)
        print(f"Saved as the baseline: {baseline.name}")
    return 1 if worse else 0


def _ask(args: argparse.Namespace, settings: Settings, store: Store, log: EventLog) -> int:
    """Hands in the request, then helps the front desk until it is answered."""
    import time

    from colony.frontdesk import Answer, ask, folder_for, recent
    from colony.schemas import TaskStatus

    after = args.after
    if after == "last":
        after = next((str(r["id"]) for r in recent(store) if r["answer"]), "none")
    try:
        task_id = ask(store, log, args.request, after)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    front = wiring.front_desk(settings, store, log)
    while (rec := store.get(task_id)) and rec.status in (TaskStatus.QUEUED, TaskStatus.RUNNING):
        if front.run_once() is None:
            time.sleep(1)
    if rec is None or rec.result is None:
        print(f"It went wrong: {rec.error if rec else 'the request is gone'}", file=sys.stderr)
        return 1
    print(Answer(**json.loads(rec.result.output)).text())
    print(f"\nFolder: {folder_for(settings.home / 'requests', task_id)}")
    return 0 if rec.result.ok else 1


def _art(args: argparse.Namespace, settings: Settings, store: Store, log: EventLog) -> int:
    from colony.studio.desk import Desk
    from colony.studio.library import Library
    from colony.studio.orders import deliver, parse

    try:
        order = parse(args.what, args.name, args.kind, args.size, args.palette)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    gate = default_gate(store, log, settings.ollama_url)
    client = wiring.agents(settings, store, log, gate, own=False)
    desk = Desk(client, log, f"The look this project wants: {args.look}", args.model)
    library = Library(settings.home / "art-library", log)
    ok, said = deliver(desk, order, library, args.out or settings.home / "orders", args.tool)
    print(said)
    return 0 if ok else 1


def _direct(args: argparse.Namespace, settings: Settings, store: Store, log: EventLog) -> int:
    from colony.planner import Director
    from colony.progress import awake

    slots = _slots(args)
    if slots is None:
        return 2
    d = wiring.director(
        args, settings, store, log, slots, default_gate(store, log, settings.ollama_url)
    )
    saved = Director.saved_plan(settings.home)
    if saved and not (args.resume or args.fresh):
        print(
            f"a stopped plan is saved (round {saved['round']} of {saved['rounds']}, "
            f"slots {', '.join(saved['slots'])}): use --resume to carry on or --fresh to "
            "discard it",
            file=sys.stderr,
        )
        return 2
    if args.resume and not saved:
        print("no stopped plan to resume", file=sys.stderr)
        return 2
    with awake():  # a run left overnight must not stop when the PC goes to sleep
        path = d.run(resume=args.resume)
    print(f"report: {path}")
    for slot, st in d.states.items():
        print(f"  {slot}: adopted in rounds {st.adopted or 'none'}")
    return 0


def _improve(args: argparse.Namespace, settings: Settings, store: Store, log: EventLog) -> int:
    import httpx

    from colony.improve import Improver
    from colony.progress import awake

    pool = _slots(args)
    if pool is None:
        return 2
    gate = default_gate(store, log, settings.ollama_url)

    def start(slots: list[str] | None, resume: bool) -> dict[str, list[int]]:
        d = wiring.director(args, settings, store, log, slots or pool, gate)
        with awake():
            path = d.run(resume=resume)
        print(f"report: {path}", file=sys.stderr)
        return {s: st.adopted for s, st in d.states.items()}

    def models_up() -> bool:
        try:
            return httpx.get(f"{settings.ollama_url}/api/version", timeout=5).is_success
        except httpx.HTTPError:
            return False

    stop = threading.Event()
    imp = Improver(
        models_up=models_up,
        side_jobs=wiring.side_jobs(args, settings, store, log, gate, stop),
        stop=stop,
        store=store,
        log=log,
        home=settings.home,
        gate=gate,
        start=start,
        slots=pool,
        per_run=args.per_run,
        cooldown_s=args.cooldown,
        every_s=args.every,
    )
    if args.once:
        print(imp.step())
        return 0

    _finish_on_ctrl_c(imp.stop, "run")
    print(f"improving {', '.join(pool)} whenever Colony is idle. Ctrl+C to stop.", file=sys.stderr)
    with awake():  # between runs too: asleep, the PC can't start the next one
        imp.run_forever()
    return 0


def _up(args: argparse.Namespace, settings: Settings, log: EventLog) -> int:
    """Start everything Colony needs and keep it running."""
    import shutil
    import subprocess
    import time

    import httpx

    from colony.improve import busy
    from colony.up import Program, Supervisor, only_one, roll
    from colony.update import Updater

    def answers(url: str) -> bool:
        try:
            return httpx.get(url, timeout=3).is_success
        except httpx.HTTPError:
            return False

    logs = settings.home / "logs"
    held = only_one(settings.home / "up.lock")
    if held is None:
        print("Colony is already running.")
        return 0

    def program(name: str, argv: list[str], url: str = "") -> Program:
        def start() -> subprocess.Popen[bytes]:
            roll(logs / f"{name}.out")
            with open(logs / f"{name}.out", "ab") as out:
                return subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT)

        if not url:
            return Program(name, start)
        return Program(name, start, lambda: answers(url), lambda: answers(url))

    me = [sys.executable, "-m", "colony"]
    programs = [
        program(
            "dashboard",
            [*me, "serve", *(["--remote"] if args.remote else [])],
            f"{DASHBOARD}/health",
        ),
        program("desk", [*me, "desk"]),
        program("improve", [*me, "improve"]),
    ]
    if ollama := shutil.which("ollama"):
        models = program("ollama", [ollama, "serve"], f"{settings.ollama_url}/api/version")
        models.ours = False
        programs.insert(0, models)
    store = Store(settings.db_path)
    updater = Updater(store, log, Path(__file__).parents[2], lambda: busy(store, None) is None)
    began = time.time()

    def interrupt() -> None:
        if sys.platform == "win32":
            os.kill(0, signal.CTRL_C_EVENT)
        else:
            os.kill(0, signal.SIGINT)

    sup = Supervisor(
        log, programs, time.time, updater,
        lambda: float(store.kv_get(STOP_KEY) or 0) > began, interrupt,
    )  # fmt: skip
    signal.signal(signal.SIGINT, lambda *_: sup.stop.set())
    names = ", ".join(p.name for p in programs)
    print(f"keeping {names} running. Output goes to {logs}. Ctrl+C stops everything.")
    sup.run()
    return 0


def _down(settings: Settings, store: Store) -> int:
    import time

    from colony.up import only_one

    store.kv_set(STOP_KEY, str(time.time()))
    for _ in range(60):
        if held := only_one(settings.home / "up.lock"):
            held.close()
            print("Colony is stopped.")
            return 0
        time.sleep(1)
    print("Colony is still running after a minute.")
    return 1


def _read(args: argparse.Namespace, settings: Settings, store: Store, log: EventLog) -> int:
    """Whoever types an address allows its site, for this run."""
    from urllib.parse import urlsplit

    from colony.gather import facts, rows
    from colony.research import ABOUT, approved
    from colony.studio.desk import Desk
    from colony.web import Reader

    hosts = {(urlsplit(u).hostname or "").removeprefix("www.") for u in args.urls} - {""}
    reader = Reader(settings.home / "web", log, allowed=approved(store) | hosts)
    got = reader.read(args.urls, follow=args.follow, browser=args.browser, fresh=args.fresh)
    out: list[dict[str, object]] = []
    if args.ask or args.fields:
        client = wiring.agents(settings, store, log, default_gate(store, log, settings.ollama_url))
        desk = Desk(client, log, ABOUT)
    for page in got.pages:
        item: dict[str, object] = {"url": page.url, "title": page.title, "read": page.how}
        if args.ask or args.fields:
            fields = [f.strip() for f in (args.fields or "").split(",") if f.strip()]
            g = rows(desk, page, fields) if fields else facts(desk, page, args.ask)
            item |= {"found": g.found, "not_in_page": g.dropped}
            item |= {"unread_characters": g.unread, "parts_cut_off": g.cut_off}
        else:
            item["text"] = page.text
        out.append(item)
    print(json.dumps({"pages": out, "refused": got.refused}, ensure_ascii=False, indent=1))
    return 0 if got.pages else 1


def _research(args: argparse.Namespace, settings: Settings, store: Store, log: EventLog) -> int:
    from colony.research import ABOUT, approved, as_text, investigate
    from colony.studio.desk import Desk
    from colony.web import Reader

    client = wiring.agents(settings, store, log, default_gate(store, log, settings.ollama_url))
    reader = Reader(settings.home / "web", log, allowed=approved(store))
    got = investigate(Desk(client, log, ABOUT), reader, args.question)
    print(json.dumps(asdict(got), ensure_ascii=False, indent=1) if args.json else as_text(got))
    return 0 if got.points else 1


def _sites(args: argparse.Namespace, store: Store) -> int:
    from colony.research import approved, change_sites

    try:
        change_sites(store, args.allow, args.remove)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    print("\n".join(sorted(approved(store))))
    return 0


def _report(args: argparse.Namespace, settings: Settings, store: Store, log: EventLog) -> int:
    import time

    from colony import reporter

    since = args.since if args.since is not None else time.time() - args.minutes * 60
    client = None if args.no_story else wiring.agents(settings, store, log, None, waits=False)
    r = reporter.build(store, log, since, title=args.title, client=client, model=args.model)
    path = reporter.save(r, settings.home / "reports", log)
    h = r["headline"]
    print(f"{path}  ({h['jobs']} jobs, {h['done']} done, {h['failed']} failed)")
    if r["narrative_error"]:
        print(f"no narrative: {r['narrative_error']}", file=sys.stderr)
    return 0


def _submit(args: argparse.Namespace, store: Store, log: EventLog) -> int:
    from colony.jobs import JobInput, submit

    if args.toy:
        from colony.toy_jobs import TOY_JOBS

        jobs = [JobInput.from_job_spec(j) for j in TOY_JOBS]
    elif args.file:
        raw = json.loads(args.file.read_text(encoding="utf-8"))
        jobs = [JobInput.model_validate(j) for j in (raw if isinstance(raw, list) else [raw])]
    else:
        print("give a JSON file or --toy", file=sys.stderr)
        return 2
    for j in jobs:
        print(f"queued {submit(store, log, j)}  {j.name}")
    return 0


def _worker(
    args: argparse.Namespace, settings: Settings, store: Store, log: EventLog, budget: ClaudeBudget
) -> int:
    from colony.manager import Manager
    from colony.worker import Worker, default_worker_id

    wid = default_worker_id()
    log = log.bind(worker=wid)  # the manager's and the GPU gate's events say which worker too
    client = wiring.agents(
        settings, store, log, None, waits=False
    )  # the worker waits between steps
    w = Worker(
        store=store,
        log=log,
        worker_id=wid,
        manager=Manager(store, log, client, budget=budget),
        client=client,
        model=args.model,
        workspaces=settings.home / "workspaces",
        gate=default_gate(store, log, settings.ollama_url),
    )
    if args.once:
        w.run_once()
        return 0
    if args.drain:
        w.drain()
        return 0

    _finish_on_ctrl_c(w.stop, "job")
    print(f"{w.worker_id} running {args.model}. Ctrl+C to stop.", file=sys.stderr)
    w.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
