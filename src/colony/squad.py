"""Squad leads: middle management, one per worker team.

Each lead watches its squad (one worker's executor and tester) all the time and keeps
management informed: what the squad is on, whether it is on track, struggling or stuck, and,
when a job ends, why it ended that way. Updates are events (the dashboard and reports show
them) and, when something changes that management should act on, messages to the manager.

Leads are code, not a model: reading a squad's events costs nothing, so they can run nonstop.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from colony.failures import classify
from colony.logs import Event, EventLog, read_since
from colony.schemas import Message, Role
from colony.store import Store

STUCK_AFTER_S = 180.0  # on a job with no event for this long
STRUGGLING_ROUNDS = 2  # failed rounds in the current job
HEARTBEAT_S = 300.0

GONE_AFTER_S = 600  # a worker that crashed without "worker.stopped" leaves the floor after this


def teams(events: list[Event], now: float) -> dict[str, int]:
    """Workers on the floor now -> team number (1, 2, ...) in order of first appearance.

    Each worker process is a new identity, so a worker leaves when it stops (or goes silent
    for GONE_AFTER_S) and team numbers are reused by whoever is running now. A squad lead
    talking about a worker is not the worker: counting that as a sign of life kept every
    stopped worker on duty for good once its "worker.stopped" scrolled out of the tail."""
    joined: dict[str, float] = {}  # when each worker (re)joined: numbers stay put while it runs
    last: dict[str, float] = {}
    stopped: set[str] = set()
    for e in events:
        w, ts = e.get("worker"), e.get("ts")
        if not (isinstance(w, str) and w and isinstance(ts, (int, float))):
            continue
        if e.get("event") == "squad.update":
            continue
        if w not in last or w in stopped:
            joined[w] = ts
        last[w] = ts
        if e.get("event") == "worker.stopped":
            stopped.add(w)
        else:
            stopped.discard(w)
    present = [w for w in last if w not in stopped and now - last[w] < GONE_AFTER_S]
    present.sort(key=lambda w: joined[w])
    return {w: k for k, w in enumerate(present, start=1)}


@dataclass
class SquadStatus:
    team: int
    worker: str
    status: str  # idle | on track | struggling | stuck
    job: str | None
    round: int
    failed_rounds: int
    last_problem: str | None
    done: int
    failed: int

    def text(self) -> str:
        if self.job is None:
            return f"Squad {self.team}: idle ({self.done} done, {self.failed} failed so far)"
        bit = f"; last problem: {self.last_problem}" if self.last_problem else ""
        return f"Squad {self.team}: {self.status} on '{self.job}', round {self.round}{bit}"


def squad_status(team: int, worker: str, events: list[Event], now: float) -> SquadStatus:
    mine = [e for e in events if e.get("worker") == worker]
    job: str | None = None
    rounds = failed_rounds = done = failed = 0
    problem: str | None = None
    last_ts = 0.0
    for e in mine:
        kind, last_ts = e.get("event"), float(e.get("ts", last_ts))
        if kind == "job.started":
            if job != e.get("job"):
                rounds = failed_rounds = 0
                problem = None
            job = str(e.get("job"))
        elif kind == "test.run":
            rounds += 1
            if e.get("failed") or e.get("errors") or e.get("timed_out"):
                failed_rounds += 1
                problem = f"{e.get('failed', 0)} test(s) failing"
        elif kind == "sandbox.rejected":
            rounds += 1
            failed_rounds += 1
            problem = classify(str(e.get("detail", "")))[1]
        elif kind == "budget.raised":
            problem = f"replies cut off; budget raised to {e.get('to')}"
        elif kind == "worker.finished":
            done += e.get("stage") == "done"
            failed += e.get("stage") != "done"
            job, rounds, failed_rounds, problem = None, 0, 0, None
    if job is None:
        status = "idle"
    elif now - last_ts > STUCK_AFTER_S:
        status = "stuck"
    elif failed_rounds >= STRUGGLING_ROUNDS:
        status = "struggling"
    else:
        status = "on track"
    return SquadStatus(team, worker, status, job, rounds, failed_rounds, problem, done, failed)


LOOK_BACK_S = 2 * 3600.0  # longer than any job


@dataclass
class SquadLeads:
    store: Store
    log: EventLog
    _said: dict[str, tuple[str, float]] = field(default_factory=dict)  # worker -> (text, when)

    def tick(self, now: float) -> list[SquadStatus]:
        events = read_since(self.log.path, now - LOOK_BACK_S)
        out = []
        on_duty = teams(events, now)
        for worker, team in on_duty.items():
            st = squad_status(team, worker, events, now)
            out.append(st)
            self._say(worker, st, now)
        for worker in [w for w in self._said if w not in on_duty]:  # the squad went home
            del self._said[worker]
            self.log.emit(
                "squad.update",
                agent="squad_lead",
                worker=worker,
                status="off duty",
                job=None,
                text="the squad's worker has stopped",
            )
        return out

    def _say(self, worker: str, st: SquadStatus, now: float) -> None:
        text = st.text()
        said, when = self._said.get(worker, ("", 0.0))
        if text == said and now - when < HEARTBEAT_S:
            return
        self._said[worker] = (text, now)
        # keyed by worker: team numbers are reused as workers come and go
        self.log.emit(
            "squad.update",
            agent=f"lead-{st.team}",
            worker=worker,
            team=st.team,
            status=st.status,
            job=st.job,
            text=text,
        )
        if st.status in ("struggling", "stuck") and text != said:
            self.store.post(
                Message(
                    kind="note",
                    sender=Role.SQUAD_LEAD,
                    recipient=Role.MANAGER,
                    body={"squad": st.team, "status": st.status, "text": text},
                )
            )
