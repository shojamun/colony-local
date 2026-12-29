"""Control-plane HTTP API. Binds to localhost by default; the dashboard talks to this."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import time
from collections.abc import AsyncIterator
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Body, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from colony import builder, chats, frontdesk, progress, proposals, remote, reporter, ui_team, update
from colony.budget import ClaudeBudget
from colony.dashboard import scene as dash
from colony.dashboard.peek import peek
from colony.floor import art, theme, world
from colony.gpu import GpuGate
from colony.health import Staff, health_report, maintenance_tick, staff_state
from colony.jobs import JobInput, submit
from colony.logs import EventLog
from colony.reviewer import LogReviewer
from colony.schemas import TaskSpec
from colony.store import Store, TaskRecord
from colony.surgery import pieces


class ArtState:
    """The art in use, reloaded whenever an adopted slot file changes."""

    def __init__(self, art_dir: Path, log: EventLog | None = None) -> None:
        self.log = log
        self.dir = art_dir
        self._sig: tuple[tuple[str, int], ...] | None = None
        self._payload: dict[str, Any] = {}

    def _signature(self) -> tuple[tuple[str, int], ...]:
        out = []
        for slot in art.SLOTS:
            p = self.dir / f"{slot}.json"
            with contextlib.suppress(OSError):
                out.append((slot, p.stat().st_mtime_ns))
        return tuple(out)

    def version(self) -> str:
        return str(self.payload()["art_version"])

    def payload(self) -> dict[str, Any]:
        sig = self._signature()
        if sig != self._sig:
            looks = art.load(self.dir, self.log)
            used = set(art.adopted_slots(self.dir))
            self._payload = {
                "art": looks.model_dump(),
                "art_version": f"{abs(hash(sig)):x}",
                "art_sources": {s: ("management" if s in used else "default") for s in art.SLOTS},
                "fixtures": [[x, y, kind] for (x, y), kind in world.fixtures().items()],
                "world": world.data(),
            }
            self._sig = sig
        return self._payload


_PAGE = Path(dash.__file__).with_name("static") / "index.html"
_INSPECT = _PAGE.with_name("inspect.html")
_ASSETS = dash.assets()


def _work(app: FastAPI, store: Store, budget: ClaudeBudget, log: EventLog, reports: Path) -> None:
    """Giving Colony work, and getting it back."""

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {**health_report(store, budget), "paused": progress.paused(store)}

    @app.post("/pause")
    def pause_all(reason: str = "", minutes: float = 0) -> dict[str, Any]:
        """Every agent stops at its next safe point and waits; nothing is lost. With
        `minutes`, Colony resumes on its own after that long."""
        for_s = min(max(minutes, 0), 7 * 24 * 60) * 60 or None
        progress.pause(store, log, reason[:200], by="dashboard", for_s=for_s)
        return {"paused": progress.paused(store)}

    @app.post("/resume")
    def resume_all() -> dict[str, Any]:
        progress.resume(store, log, by="dashboard")
        return {"paused": progress.paused(store)}

    @app.post("/tasks", status_code=201)
    def create_task(spec: TaskSpec) -> dict[str, str]:
        try:
            task_id = store.enqueue(spec)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, "task id already exists") from exc
        log.emit("task.enqueued", task_id=task_id, role=spec.role.value)
        return {"id": task_id}

    @app.get("/tasks/{task_id}")
    def get_task(task_id: str) -> TaskRecord:
        rec = store.get(task_id)
        if rec is None:
            raise HTTPException(404, "no such task")
        return rec

    @app.post("/jobs", status_code=201)
    def create_job(job: JobInput) -> dict[str, str]:
        return {"id": submit(store, log, job)}

    @app.post("/requests", status_code=201)
    def make_request(
        body: Annotated[str, Body(embed=True, alias="request")],
        after: Annotated[str | None, Body(embed=True)] = None,
    ) -> dict[str, str]:
        """Anything, in plain words: the front desk gives it to the right teams. `after`: the
        request it follows up on."""
        try:
            return {"id": frontdesk.ask(store, log, body, after)}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/requests")
    def requests(drawings: bool = False) -> list[dict[str, Any]]:
        return frontdesk.recent(store, having=".png" if drawings else "")

    @app.get("/requests/{task_id}/{name:path}")
    def request_file(task_id: str, name: str) -> FileResponse:
        path = frontdesk.delivered(store, reports.parent / "requests", task_id, name)
        if path is None:
            raise HTTPException(404, "no such file")
        # code is shown as text, never run by the browser
        kind = "image/png" if path.suffix == ".png" else "text/plain; charset=utf-8"
        return FileResponse(path, media_type=kind, headers={"X-Content-Type-Options": "nosniff"})

    @app.post("/requests/{task_id}/stop")
    def stop_request(task_id: str) -> dict[str, bool]:
        """`stopped` is false when it was already answered."""
        return {"stopped": frontdesk.stop(store, log, task_id)}

    @app.get("/inbox")
    def inbox() -> list[dict[str, Any]]:
        """Questions the manager couldn't settle, waiting for the user."""
        return [m.model_dump() for m in store.inbox(None) if m.kind == "question"]


class ChatChange(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    pinned: bool | None = None
    archived: bool | None = None


def _chats(app: FastAPI, store: Store, log: EventLog) -> None:
    """Conversations: see `chats`."""
    chats.bring_in(store)

    def found(chat_id: str) -> dict[str, Any]:
        chat = store.chat_get(chat_id)
        if chat is None:
            raise HTTPException(404, "no such chat")
        return chat

    def say(words: str, chat: str | None, again: str | None = None) -> dict[str, str | None]:
        try:
            task_id = frontdesk.ask(store, log, words, chat=chat, again=again)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        rec = store.get(task_id)
        return {"id": task_id, "chat": rec.chat_id if rec else None}

    @app.get("/chats")
    def list_chats(q: str = "", archived: bool = False) -> list[dict[str, Any]]:
        return store.chats(q.strip()[:200], archived)

    @app.post("/chats", status_code=201)
    def new_chat(request: Annotated[str, Body(embed=True)]) -> dict[str, str | None]:
        """A chat begins with its first message, so there are no empty ones."""
        return say(request, None)

    @app.get("/chats/stream")
    def chat_stream(request: Request, chat: str = "") -> StreamingResponse:
        """The chats, and the messages of one, as they change (server-sent events)."""
        news = chats.stream(
            store, chat, lambda t: frontdesk.step_states(store, t), request.is_disconnected
        )
        return StreamingResponse(
            news, media_type="text/event-stream", headers={"Cache-Control": "no-store"}
        )

    @app.post("/chats/ready", status_code=204)
    def ready() -> None:
        """Someone is about to write: load the model now, so the answer doesn't wait for it."""
        progress.expect(store)

    @app.post("/chats/{chat_id}/messages", status_code=201)
    def send(
        chat_id: str,
        request: Annotated[str, Body(embed=True)],
        again: Annotated[str | None, Body(embed=True)] = None,
    ) -> dict[str, str | None]:
        found(chat_id)
        return say(request, chat_id, again)

    @app.patch("/chats/{chat_id}")
    def change_chat(chat_id: str, change: ChatChange) -> dict[str, Any]:
        found(chat_id)
        if fields := change.model_dump(exclude_none=True):
            store.chat_set(chat_id, **fields)
        return found(chat_id)

    @app.get("/chats/{chat_id}/export")
    def export(chat_id: str) -> Response:
        """The whole conversation as a Markdown file."""
        words = chats.as_markdown(store, found(chat_id))
        kept = {"Content-Disposition": f'attachment; filename="colony-chat-{chat_id[:8]}.md"'}
        return Response(words, media_type="text/markdown; charset=utf-8", headers=kept)


def _pages(app: FastAPI, store: Store, log: EventLog, reports: Path, looks: ArtState) -> None:
    """The dashboard's page, and what it draws."""

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/dashboard")

    @app.get("/dashboard", include_in_schema=False)
    def dashboard() -> FileResponse:
        # no-cache: browsers check for a newer page each visit (a 304 when unchanged)
        return FileResponse(_PAGE, media_type="text/html", headers={"Cache-Control": "no-cache"})

    @app.get("/dashboard/{name}.js", include_in_schema=False)
    def script(name: Literal["world", "play", "chat"]) -> FileResponse:
        path = _PAGE.with_name(f"{name}.js")
        return FileResponse(
            path, media_type="text/javascript", headers={"Cache-Control": "no-cache"}
        )

    @app.get("/dashboard/theme.css", include_in_schema=False)
    def theme_css(ui: str = "") -> Response:
        name = "candidate" if ui == "candidate" else "theme"
        css = theme.load(reports.parent / "ui", name).css()
        return Response(css, media_type="text/css", headers={"Cache-Control": "no-cache"})

    @app.get("/dashboard/inspect", include_in_schema=False)
    def inspect_page() -> FileResponse:
        return FileResponse(_INSPECT, media_type="text/html")

    @app.post("/dashboard/inspection", status_code=204)
    def inspection(run: str, found: ui_team.Inspection) -> None:
        """What the inspect page measured. Only the run the inspector is waiting for counts."""
        if not ui_team.receive(store, run, found):
            raise HTTPException(409, "no inspection is waiting for this")

    @app.get("/dashboard/scene")
    def dashboard_scene() -> dict[str, Any]:
        return dash.scene(dash.tail_events(log.path), time.time())

    @app.get("/dashboard/agents/{name}")
    def dashboard_agent(name: str) -> dict[str, Any]:
        """What one agent on the floor is doing, for whoever clicks it."""

        def request(task_id: str) -> tuple[str, str | None]:
            rec = store.get(task_id)
            return (rec.spec.instructions, rec.chat_id) if rec else ("", None)

        def live(task_id: str) -> dict[str, Any] | None:
            now: dict[str, Any] | None = json.loads(store.kv_get(chats.LIVE + task_id) or "null")
            return now

        return peek(dash.tail_events(log.path), name, time.time(), request, live)

    @app.get("/dashboard/assets")
    def dashboard_assets() -> dict[str, Any]:
        return {**_ASSETS, **looks.payload()}

    @app.get("/dashboard/stream")
    def dashboard_stream(request: Request) -> StreamingResponse:
        """Live scene updates as server-sent events."""
        updates = dash.stream(
            log.path,
            time.time,
            request.is_disconnected,
            extra=lambda: {"art_version": looks.version()},
        )
        return StreamingResponse(
            updates, media_type="text/event-stream", headers={"Cache-Control": "no-store"}
        )


def _views(
    app: FastAPI,
    store: Store,
    budget: ClaudeBudget,
    log: EventLog,
    reports: Path,
    reviewer: LogReviewer | None,
) -> None:
    """What the agents did, know and suggest."""

    @app.get("/budget")
    def get_budget() -> dict[str, Any]:
        return budget.snapshot()

    @app.get("/findings")
    def findings() -> list[dict[str, Any]]:
        return [asdict(f) for f in reviewer.recent] if reviewer else []

    @app.get("/proposals")
    def get_proposals() -> dict[str, Any]:
        """Bigger improvements waiting for the user, and how usable the dashboard is."""
        built = {k: b.model_dump() for k, b in builder.builds(store).items()}
        src = Path(__file__).parent
        plans = [
            {
                **p,
                "build": built.get(p["key"]),
                "can_build": p["team"] == "ai" or bool(pieces(src, p["modules"])),
            }
            for p in proposals.board(store)
        ]
        return {"proposals": plans, "ui": ui_team.summary(store), "update": update.last(store)}

    @app.post("/proposals/{key}/{choice}")
    def decide(key: str, choice: proposals.Choice) -> dict[str, bool]:
        if not proposals.decide(store, log, key, choice):
            raise HTTPException(404, "no such proposal")
        return {"ok": True}

    @app.get("/staff")
    def staff_view() -> dict[str, Any]:
        """What the always-on agents know: squad status, efficiency, lessons, quality."""
        return staff_state(store, dash.tail_events(log.path), store.clock())

    @app.get("/history")
    def history() -> dict[str, Any]:
        """Every plan and what came of each slot, each slot's memory, and what the
        improvement loop is doing now."""
        from colony import audit, coach, improve, memory, optimize
        from colony.floor.art import SLOTS

        return {
            **memory.history(store, list(SLOTS), reports),
            "now": improve.status(store, reports.parent),
            "coach": coach.summary(store),
            "optimize": optimize.summary(store),
            "audits": audit.history(store)[::-1],
        }

    @app.get("/reports")
    def list_reports() -> list[dict[str, Any]]:
        return reporter.list_reports(reports)

    @app.get("/reports/{report_id}")
    def get_report(report_id: str) -> dict[str, Any]:
        r = reporter.load(reports, report_id)
        if r is None:
            raise HTTPException(404, "no such report")
        return r


def create_app(
    store: Store,
    budget: ClaudeBudget,
    log: EventLog,
    reviewer: LogReviewer | None = None,
    maintenance_interval_s: float | None = None,
    gate: GpuGate | None = None,
    reports_dir: Path | None = None,
    art_dir: Path | None = None,
    staff: Staff | None = None,
    token: str | None = None,
) -> FastAPI:
    reports = reports_dir if reports_dir is not None else log.path.parent.parent / "reports"
    looks = ArtState(art_dir if art_dir is not None else log.path.parent.parent / "art", log)

    async def _maintenance_loop(interval: float) -> None:
        while True:
            try:
                # with staff on duty, the resolver runs the log reviewer itself
                await asyncio.to_thread(
                    maintenance_tick, store, log, None if staff else reviewer, gate
                )
                progress.expire(store, log)  # a timed pause whose time is up
                if staff:
                    await asyncio.to_thread(staff.tick, store.clock())
            except Exception as exc:  # the loop must never die
                log.emit("maintenance.error", level="error", error=repr(exc))
            await asyncio.sleep(interval)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task = (
            asyncio.create_task(_maintenance_loop(maintenance_interval_s))
            if maintenance_interval_s
            else None
        )
        log.emit("control_plane.started")
        yield
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        log.emit("control_plane.stopped")

    app = FastAPI(title="colony control plane", lifespan=lifespan)
    remote.guard(app, token)

    _work(app, store, budget, log, reports)
    _chats(app, store, log)
    _pages(app, store, log, reports, looks)
    _views(app, store, budget, log, reports, reviewer)
    return app
