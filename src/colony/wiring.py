"""How Colony is put together: which agents get which models, stores, logs and helpers."""

from __future__ import annotations

import argparse
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from colony.config import Settings
from colony.gpu import GpuGate, default_gate
from colony.health import Staff
from colony.logs import EventLog
from colony.models import SECOND_MODEL
from colony.reviewer import LogReviewer
from colony.schemas import new_id
from colony.store import Store

if TYPE_CHECKING:
    from colony.agents import JobSpec
    from colony.builder import Builder
    from colony.coach import Advice, Coach
    from colony.frontdesk import FrontDesk
    from colony.improve import SideJob
    from colony.live import Live
    from colony.models import ModelClient
    from colony.optimize import Optimizer
    from colony.planner import Director
    from colony.scorecard import Case, Examiner, Said
    from colony.turns import Turns


def agents(
    settings: Settings,
    store: Store,
    log: EventLog,
    gate: GpuGate | None,
    own: bool = True,
    waits: bool = True,
    live: Live | None = None,
    turns: Turns | None = None,
) -> ModelClient:
    """The local models, as every agent gets them: with the code tool. `own`: scripts may read
    Colony's log and source. `waits`: calls wait while Colony is paused or a game has the GPU.
    `live`: follows every reply, and can stop the work. Only who serves people has one: everyone
    else waits for them. `turns`: whose turn it is, for work side by side."""
    from colony.coding import CodingClient, about_colony
    from colony.gpu import YieldingClient
    from colony.models import OllamaClient
    from colony.progress import hold, let_people_first
    from colony.turns import TurnClient

    local: ModelClient = OllamaClient(settings.ollama_url, think=False, live=live)
    if waits:
        nap = live.nap if live else time.sleep  # a stop also ends the waiting
        if gate:
            gate.sleep = nap

        def wait() -> None:
            if live is None:
                let_people_first(store)
            hold(store, gate, nap)

        local = YieldingClient(local, wait)
    if turns:
        local = TurnClient(local, turns)
    names = about_colony(log, Path(__file__).parent) if own else {}
    return CodingClient(local, log, names)


def front_desk(settings: Settings, store: Store, log: EventLog, lane: int = 1) -> FrontDesk:
    """`lane`: there can be several, each with its own request."""
    from colony.coach import advice_from
    from colony.frontdesk import ABOUT, FrontDesk
    from colony.live import Live
    from colony.models import SMART_MODEL, OllamaClient
    from colony.progress import paused
    from colony.studio.desk import Desk
    from colony.teams import everyone
    from colony.worker import default_worker_id

    live, log = Live(), log.bind()
    log.heard = live.event
    gate = default_gate(store, log, settings.ollama_url)
    # own=False: what strangers wrote on the web may be on these desks
    client = agents(settings, store, log, gate, own=False, live=live)
    desk = Desk(client, log, ABOUT)

    def warm() -> None:
        if not paused(store) and (gate is None or gate.tick()):
            began = time.monotonic()
            OllamaClient(settings.ollama_url).load(SMART_MODEL)
            took = round((time.monotonic() - began) * 1000)
            log.emit("model.loaded", agent="front_desk", model=SMART_MODEL, load_ms=took)

    return FrontDesk(
        store=store,
        desk=desk,
        teams=everyone(desk, SECOND_MODEL, store, settings.home),
        folder=settings.home / "requests",
        worker_id=f"{default_worker_id()}-{lane}",
        advice=advice_from(store),
        live=live,
        warm=warm,
    )


def examiner(
    settings: Settings,
    store: Store,
    gate: GpuGate | None,
    advice: Advice,
    heard: list[str] | None = None,
    turns: Turns | None = None,
) -> Examiner:
    """The teams as they are, with this advice, for the evals."""
    from colony.codeteam import CodeTeam
    from colony.frontdesk import ABOUT, FrontDesk
    from colony.scorecard import Examiner
    from colony.studio.desk import Desk
    from colony.teams import everyone

    home = settings.home / "evals"
    # a queue and a log of their own: trial failures aren't Colony's, and nobody learns from them
    apart, trials = Store(":memory:"), EventLog(home / "events.jsonl")
    desk = Desk(
        agents(settings, store, trials, gate, own=False, turns=turns), trials, ABOUT, heard=heard
    )
    teams = everyone(desk, SECOND_MODEL, apart, home, advice)
    leads = replace(desk, advice=advice("code"))
    return Examiner(
        desk=desk,
        code=CodeTeam(leads, SECOND_MODEL, apart, home / "workspaces"),
        front=FrontDesk(apart, desk, teams, home / "requests", advice=advice),
        teams=teams,
        folder=home / "delivered" / new_id()[:8],  # its own: several may work at once
    )


def director(
    args: argparse.Namespace,
    settings: Settings,
    store: Store,
    log: EventLog,
    slots: list[str],
    gate: GpuGate | None,
) -> Director:
    from colony.planner import Director

    goal = (
        Path(args.goal[1:]).read_text(encoding="utf-8") if args.goal.startswith("@") else args.goal
    )
    # management waits for its turn too: while paused, and while a game has the GPU
    client: ModelClient = agents(settings, store, log, gate)
    return Director(
        store=store,
        log=log,
        client=client,
        home=settings.home,
        goal=goal,
        slots=slots,
        rounds=args.rounds,
        model=args.model,
        staff=staff(store, log, LogReviewer(log, store), settings),
    )


def side_jobs(
    args: argparse.Namespace,
    settings: Settings,
    store: Store,
    log: EventLog,
    gate: GpuGate | None,
    stop: threading.Event,
) -> list[SideJob]:
    """What Colony does for itself when idle, in the order it is tried."""
    from colony import optimize, ui_team
    from colony.architect import Architect
    from colony.audit import AuditTeam
    from colony.research import ABOUT, Findings, approved, investigate
    from colony.studio.desk import Desk
    from colony.web import Reader

    client = agents(settings, store, log, gate)

    def research(question: str) -> Findings:
        reader = Reader(settings.home / "web", log, allowed=approved(store))
        # a second turn makes up for a wrong guess; more went on after it had enough
        return investigate(Desk(client, log, ABOUT), reader, question, turns=2)

    inspector = ui_team.Inspector(store, args.dashboard)
    src = Path(__file__).parent
    architect = Architect(
        store=store,
        log=log,
        client=client,
        src=src,
        findings=lambda: list(optimize.summary(store)["findings"]),
        research=research,
    )
    jobs: list[SideJob] = [
        builder(settings, store, log, gate),
        AuditTeam(store, log, settings.home, src, args.dashboard, architect.designs),
        architect,
        ui_team.UiTeam(
            store=store,
            log=log,
            client=client,
            ui_dir=settings.home / "ui",
            inspect=inspector.run,
        ),
    ]
    # better results before faster ones: the experiments get the time the coach has no use for
    jobs.append(coach(settings, store, log, gate, stop))
    if not args.no_optimize:
        jobs.append(optimizer(settings, store, log, gate))
    return jobs


def builder(settings: Settings, store: Store, log: EventLog, gate: GpuGate | None) -> Builder:
    from colony.builder import Builder
    from colony.coding import without_code
    from colony.github import GitHub
    from colony.models import SMART_MODEL
    from colony.rewrite import Rewriter
    from colony.studio.desk import Desk

    src = Path(__file__).parent
    client = without_code(agents(settings, store, log, gate))  # its prompts hold web notes
    return Builder(
        store=store,
        log=log,
        # the reviewer isn't the model that writes first
        desk=Desk(client, log, "You look after Colony's own code.", SMART_MODEL),
        rewriter=Rewriter(client, log, (SMART_MODEL, SECOND_MODEL)),
        repo=GitHub(settings.home / "repo", src.parent.parent),
        src=src,
    )


def coach(
    settings: Settings, store: Store, log: EventLog, gate: GpuGate | None, stop: threading.Event
) -> Coach:
    from colony import scorecard as sc
    from colony.coach import Coach, advice_from
    from colony.improve import busy
    from colony.sandbox import drop_old
    from colony.studio.desk import Desk
    from colony.turns import Turns

    for old in ("delivered", "workspaces"):  # what past tests made: nobody reads it again
        drop_old(settings.home / "evals" / old, 14 * 86400.0)
    turns = Turns()
    there = (sc.FOLDER / "route.toml").exists()  # they aren't in an installed package
    then = sc.read(sc.FOLDER / "baseline.json")

    def watch(case: Case) -> tuple[Said, list[str]]:
        heard: list[str] = []
        return examiner(settings, store, gate, advice_from(store), heard).once(case), heard

    return Coach(
        store=store,
        log=log,
        desk=Desk(agents(settings, store, log, gate), log, "You help AI teams get better."),
        cases=sc.load() if there else [],
        once=lambda advice, case: examiner(settings, store, gate, advice, turns=turns).once(case),
        turns=turns,
        watch=watch,
        interrupted=lambda: stop.is_set() or busy(store, gate) is not None,
        baseline={k: "pass" if s.solid else "fail" for k, s in then.items()},
    )


def optimizer(settings: Settings, store: Store, log: EventLog, gate: GpuGate | None) -> Optimizer:
    """Trials rebuild real jobs in a scratch store and log of their own, so they never look
    like work to the rest of Colony; every model call still waits for a pause or a game."""
    import shutil
    import tempfile

    import httpx

    from colony.coding import CodingClient
    from colony.gpu import YieldingClient
    from colony.models import OllamaClient
    from colony.optimize import Config, Optimizer, Outcome
    from colony.pipeline import Stage, run_job
    from colony.progress import awake, hold, let_people_first

    trial_log = EventLog(settings.home / "logs" / "optimize.jsonl")
    spaces = settings.home / "optimize"

    def wait() -> None:
        let_people_first(store)
        hold(store, gate)

    def run(job: JobSpec, cfg: Config, own_model: str) -> Outcome:
        client = CodingClient(
            YieldingClient(
                OllamaClient(settings.ollama_url, think=cfg.think, num_ctx=cfg.num_ctx),
                wait,
            ),
            trial_log,
        )
        spaces.mkdir(parents=True, exist_ok=True)
        ws = Path(tempfile.mkdtemp(dir=spaces))
        scratch = Store(":memory:")
        try:
            with awake():
                rep = run_job(
                    job,
                    client=client,
                    model=cfg.model or own_model,
                    store=scratch,
                    log=trial_log,
                    workspaces=ws,
                )
        finally:
            scratch.close()
            shutil.rmtree(ws, ignore_errors=True)
        return Outcome(
            job=job.name,
            passed=rep.stage == Stage.DONE,
            wall_s=round(rep.wall_ms / 1000, 1),
            tokens=rep.tokens_out,
            rounds=len(rep.rounds),
        )

    def models() -> list[str]:
        try:
            tags = httpx.get(f"{settings.ollama_url}/api/tags", timeout=5).json()["models"]
        except (httpx.HTTPError, KeyError, ValueError):
            return []
        # only models that fit the 12 GB card with room for the context
        return sorted(m["name"] for m in tags if m.get("size", 0) < 11e9)

    return Optimizer(store=store, log=log, run=run, models=models)


def staff(store: Store, log: EventLog, reviewer: LogReviewer, settings: Settings) -> Staff:
    """The always-on agents: squad leads report every tick, efficiency measures every
    minute, the resolver (log reviewer) fixes repeated failures every minute."""
    from colony.efficiency import Efficiency
    from colony.quality import Quality
    from colony.resolver import Resolver
    from colony.squad import SquadLeads

    trials = settings.home / "evals" / "events.jsonl"
    return Staff(
        log,
        [
            ("squad_leads", SquadLeads(store, log), 0.0),
            (
                "efficiency",
                Efficiency(store, log, trials=trials),
                60.0,
            ),
            ("resolver", Resolver(store, log, reviewer), 60.0),
            ("quality", Quality(store, log), 60.0),
        ],
    )
