"""Conversations with Colony. Each message is a request to the front desk, and its answer.

history   every message stays in the store, found again by its words
context   a message brings along what was said before: the latest answers, and a short summary
          of everything older, so that a long chat still fits the model
reuse     the same question again within a day gets the answer it got
stream    whatever changes, as it changes, for as long as somebody looks
"""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from colony.schemas import Role, TaskStatus
from colony.store import Store, TaskRecord
from colony.studio.desk import Desk, form, text

TITLE = 60  # characters of the first message
# Characters of each earlier answer that comes along, latest first. Together with the summary this
# is a third of the model's window at most; the rest is for the work.
SHOWN = (2500, 1200, 500, 500, 500)
ASKED = 600  # characters of each earlier message
KEEP = 2  # messages that stay in full when the older ones are summed up
REUSE_S = 24 * 3600.0
POLL_S = 0.25

NOW = "Their new message, the only thing to do now:\n"
# Without this start and end, a message about crabs, long after one about knots, got the knots
# written once more.
_SO_FAR = (
    """The conversation so far. All of it is finished, and nobody is working on it any more.
It is only here so that you know what they mean:

{turns}The end of the conversation so far. """
    + NOW
)
_TURN = """They asked: {request}
They got: {answer}

"""
_BEFORE = """At first, in short: {summary}

"""
_SUM_UP = """This is the start of a conversation with someone who asks our teams for things.
{summary}{turns}
Sum it up for whoever goes on with it and can't read it, in at most 200 words: what they asked for,
what they got, with the names, numbers and file names, and what they said about themselves, or like
or don't want. Only what is there. Nobody works on any of it now, so don't say what is missing."""


def title_of(message: str) -> str:
    words = " ".join(message.split())
    return words if len(words) <= TITLE else words[: TITLE - 3].rsplit(" ", 1)[0] + "..."


def answer_of(rec: TaskRecord) -> dict[str, Any] | None:
    return json.loads(rec.result.output) if rec.result else None


def in_text(answer: dict[str, Any]) -> str:
    """An answer as the next agent, or a file, gets it."""
    missing = f" {answer['missing']}" if answer["missing"] else ""
    out = [f"{answer['status'].capitalize()}.{missing}"]
    for s in answer["steps"]:
        out += ["", f"## {s['team']}: {'done' if s['ok'] else 'not done'}", str(s["said"])]
        if s["files"]:
            out.append("Files: " + ", ".join(s["files"]))
    return "\n".join(out)


# --- what a message brings along ----------------------------------------------------------------


def _answered(store: Store, chat_id: str, before: TaskRecord | None = None) -> list[TaskRecord]:
    """The messages of a chat that got something, oldest first."""
    turns = store.turns(chat_id)
    if before is not None:
        turns = turns[: next((n for n, t in enumerate(turns) if t.id == before.id), None)]
    return [t for t in turns if (a := answer_of(t)) and a["steps"]]


def _in_short(rec: TaskRecord, most: int) -> str:
    answer = answer_of(rec)
    assert answer is not None
    return _TURN.format(request=rec.spec.instructions[:ASKED], answer=in_text(answer)[:most])


def context(store: Store, task: TaskRecord) -> str:
    """What was said before this message, for whoever works on it. "" for a first one."""
    chat = store.chat_get(task.chat_id) if task.chat_id else None
    if chat is None:
        return ""
    # asked to do one again, nobody should copy what they did
    first = store.get(str(task.spec.inputs.get("again") or "")) or task
    turns = _answered(store, chat["id"], first)
    recent = turns[chat["summed"] :][-len(SHOWN) :]
    parts = [_in_short(t, most) for t, most in zip(reversed(recent), SHOWN, strict=False)]
    # doing one of the first again, the summary would be about what came after it
    before = chat["summary"] and len(turns) >= chat["summed"]
    if before:
        parts.append(_BEFORE.format(summary=chat["summary"]))
    return _SO_FAR.format(turns="".join(reversed(parts))) if parts else ""


def sum_up(store: Store, desk: Desk, chat_id: str) -> bool:
    """Folds the older messages of a chat into its summary once there are too many to bring along.
    Several at a time, so that most messages don't pay for it."""
    chat = store.chat_get(chat_id)
    if chat is None:
        return False
    fresh = _answered(store, chat_id)[chat["summed"] :]
    if len(fresh) < len(SHOWN):
        return False
    old = fresh[:-KEEP]
    so_far = f"Before that: {chat['summary']}\n\n" if chat["summary"] else ""
    prompt = _SUM_UP.format(summary=so_far, turns="".join(_in_short(t, 1500) for t in old))
    said = desk.ask("front_desk", prompt, form({"summary": text(1500)}), 700)
    if said is None or not said["summary"].strip():
        return False  # they still come along as they are, and the next message tries again
    store.chat_set(chat_id, summary=said["summary"].strip(), summed=chat["summed"] + len(old))
    desk.log.emit("chat.summed_up", agent="front_desk", chat=chat_id, messages=len(old))
    return True


# --- answers used again -------------------------------------------------------------------------


def same_before(store: Store, task: TaskRecord) -> TaskRecord | None:
    """The same message, answered in full less than a day ago, with nothing said before either."""
    if task.spec.inputs.get("again"):
        return None
    since = store.clock() - REUSE_S
    for rec in store.same_request(task.spec.instructions, since):
        answer = answer_of(rec)
        if answer and answer["status"] == "done" and answer.get("alone"):
            return rec
    return None


def hand_over(old: Path, new: Path) -> None:
    """The files of an answer, for the request that gets the same one."""
    if old.is_dir():
        shutil.copytree(old, new, dirs_exist_ok=True)


# --- for the dashboard --------------------------------------------------------------------------

LIVE = "live:"


def turn(store: Store, rec: TaskRecord, progress: Callable[[str], Any]) -> dict[str, Any]:
    open_ = rec.status in (TaskStatus.QUEUED, TaskStatus.RUNNING)
    return {
        "id": rec.id,
        "request": rec.spec.instructions,
        "state": rec.status.value,
        "asked": rec.created_at,
        "ts": rec.updated_at,
        "answer": answer_of(rec),
        "error": rec.error,
        "progress": progress(rec.id) if open_ else [],
        "live": json.loads(store.kv_get(LIVE + rec.id) or "null") if open_ else None,
    }


def bring_in(store: Store) -> int:
    """Requests from before there were chats: each with its follow-ups becomes one."""
    chats: dict[str, str] = {}
    old = store.without_chat(Role.FRONT_DESK)
    for rec in old:
        chat_id = chats.get(rec.spec.parent_id or "")
        if chat_id is None:
            chat_id = store.chat_new(title_of(rec.spec.instructions), rec.created_at)
        chats[rec.id] = chat_id
        store.put_in_chat(rec.id, chat_id)
    return len(old)


def as_markdown(store: Store, chat: dict[str, Any]) -> str:
    out = [f"# {chat['title']}"]
    for t in store.turns(chat["id"]):
        answer = answer_of(t)
        out += ["", "**You:**", "", t.spec.instructions, "", "**Colony:**", ""]
        out.append(in_text(answer) if answer else t.error or t.status.value)
    return "\n".join(out) + "\n"


async def stream(
    store: Store,
    chat_id: str,
    progress: Callable[[str], Any],
    gone: Callable[[], Awaitable[bool]],
) -> AsyncIterator[str]:
    """The list of chats and the messages of one, then every change. A page that connects again
    gets it all again, so nothing is missed. While nothing changes this asks SQLite for one
    number."""
    seen: dict[str, str] = {}
    version: tuple[int, int] | None = None
    quiet = 0.0

    def changes() -> list[str]:
        items: dict[str, Any] = {"chats": store.chats()}
        if chat_id:
            for rec in store.turns(chat_id):
                items[rec.id] = turn(store, rec, progress)
        out = []
        for key, item in items.items():
            data = json.dumps({"chats": item} if key == "chats" else {"turn": item})
            if seen.get(key) != data:
                seen[key] = data
                out.append(f"data: {data}\n\n")
        return out

    while not await gone():
        now = store.version()
        news = await asyncio.to_thread(changes) if now != version else []
        version = now
        for n in news:
            yield n
        quiet = 0.0 if news else quiet + POLL_S
        if quiet >= 15:  # so that a dead connection is noticed
            quiet = 0.0
            yield ": still here\n\n"
        await asyncio.sleep(POLL_S)
