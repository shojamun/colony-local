"""A look over one agent's shoulder: what it is on, what it is writing, what it did before."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from colony.dashboard.scene import ended, on_the_floor, still_at_it
from colony.live import in_words
from colony.logs import Event
from colony.people import role_of

LINES = 5
WORDS = 70  # characters of a request or a detail
JUST_S = 20.0
TAIL = 600  # characters of what is being written

# What an event says about whoever caused it, with the field that tells it best.
_DID = {
    "art.directed": ("Described how to draw", "piece"),
    "art.nothing_found": ("Found no drawing of", "name"),
    "builder.gave_up": ("Gave up on", "title"),
    "builder.merged": ("Merged", "title"),
    "builder.started": ("Took on", "title"),
    "coach.adopted": ("Taught the teams", "advice"),
    "coach.rejected": ("Dropped the idea", "advice"),
    "coach.trying": ("Trying out", "advice"),
    "efficiency.alert": ("Noticed", "text"),
    "gpu.yield": ("Made room for", "top"),
    "improve.waiting": ("Started nothing new:", "reason"),
    "lint.run": ("Checked the style, issues left:", "issues"),
    "manager.triage": ("Decided what happens after a failure:", "reason"),
    "optimize.finding": ("Learned", "why"),
    "optimize.started": ("Measuring", "setting"),
    "plan.accepted": ("Accepted a draft:", "reason"),
    "plan.adopted": ("Adopted new art:", "reason"),
    "plan.kept": ("Kept things as they are:", "reason"),
    "plan.rejected": ("A draft didn't make it:", "reason"),
    "plan.returned": ("Sent a draft back:", "reason"),
    "plan.reviewed": ("Reviewed a draft:", "reason"),
    "plan.strategy": ("Chose the theme", "theme"),
    "quality.review": ("Scored a job out of 10:", "score"),
    "report.written": ("Wrote the report", "title"),
    "request.answered": ("Handed over the answer", ""),
    "request.received": ("Took in a request", ""),
    "request.stopped": ("Was asked to stop", ""),
    "research.finished": ("Finished the research on", "question"),
    "research.started": ("Looking into", "question"),
    "resolver.escalated": ("Passed on a problem:", "signature"),
    "resolver.resolved": ("Wrote down a lesson:", "lesson"),
    "review.finding": ("Spotted in the log:", "message"),
    "sandbox.rejected": ("Has to start over:", "detail"),
    "web.read": ("Opened", "url"),
}


def _short(text: Any) -> str:
    said = " ".join(str(text).split())
    return said if len(said) <= WORDS else said[:WORDS].rstrip() + "\u2026"


def did(e: Event) -> str:
    """One thing an agent did, or "" for what is only bookkeeping."""
    kind = e.get("event")
    if kind in _DID:
        lead, key = _DID[kind]
        if key and e.get(key) in (None, ""):
            return ""
        return f"{lead} {_short(e[key])}" if key else lead
    return _short(in_words(e))


def peek(
    events: list[Event],
    name: str,
    now: float,
    request: Callable[[str], tuple[str, str | None]],
    live: Callable[[str], dict[str, Any] | None],
) -> dict[str, Any]:
    """What `name` is up to. `request`: the words of a request and the chat it is in. `live`: how
    a request that is being worked on looks now, or None."""
    role = role_of(name)  # None for a name that is nobody's
    mine = [
        e
        for e in on_the_floor(events, now)
        if e.get("agent") == name and isinstance(e.get("ts"), int | float)
    ]
    jobs = {str(e["worker"]): str(e.get("job", "")) for e in events if _starts_job(e)}

    def topic(e: Event) -> tuple[str, str | None]:
        rid = e.get("request_id") or (
            e.get("task_id") if str(e.get("event")).startswith("request.") else None
        )
        if rid:
            words, chat = request(str(rid))
            return _short(words), chat
        return _short(e.get("job") or jobs.get(str(e.get("worker")), "")), None

    out: dict[str, Any] = {"busy": False, "since": None, "on": "", "chat": None, "text": ""}
    busy = bool(mine) and still_at_it(mine[-1], ended(events), now)
    if busy or (mine and now - mine[-1]["ts"] < JUST_S):
        e = mine[-1]
        out["on"], out["chat"] = topic(e)
        out["busy"], out["since"] = busy, e["ts"]
        shown = live(str(e["request_id"])) if busy and e.get("request_id") else None
        if shown and shown.get("by") == role:
            text = str(shown.get("text", ""))
            cut = text[-TAIL:].partition(" ")[2] if len(text) > TAIL else text
            out["text"] = cut if cut == text else "\u2026 " + cut
    return {**out, "recent": _recent(mine, topic)}


def _starts_job(e: Event) -> bool:
    return e.get("event") == "job.started" and isinstance(e.get("worker"), str)


def _recent(
    mine: list[Event], topic: Callable[[Event], tuple[str, str | None]]
) -> list[dict[str, Any]]:
    """The latest things it did, newest first. Thinking about one thing is one line, however
    many calls it took, and so is the same thing done again and again."""
    out: list[dict[str, Any]] = []
    thought: dict[str, dict[str, Any]] = {}
    for e in reversed(mine):
        if len(out) == LINES:
            break
        on = topic(e)[0]
        if e["event"] == "model.call":
            if on not in thought:
                thought[on] = {"ts": e["ts"], "on": on, "calls": 0, "ms": 0}
                out.append(thought[on])
            thought[on]["calls"] += 1
            thought[on]["ms"] += int(e.get("latency_ms") or 0)
        elif (text := did(e)) and not (out and out[-1].get("text") == text):
            out.append({"ts": e["ts"], "on": on, "text": text})
    for line in thought.values():
        ms, calls = line.pop("ms"), line.pop("calls")
        times = f" in {calls} goes" if calls > 1 else ""
        line["text"] = f"Thought for {max(1, round(ms / 1000))} s{times}"
    return out
