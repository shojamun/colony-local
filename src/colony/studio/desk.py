"""What everyone on a team works with: a model that fills in forms, and the loop from a first
draft to work a lead is content with. Not about art: any team can use it."""

from __future__ import annotations

import base64
import contextlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from colony.coding import acting
from colony.logs import EventLog
from colony.models import SMART_MODEL, ChatMessage, Completion, ModelClient, TooLong, strip_thinking

Schema = dict[str, Any]
HEX: Schema = {"type": "string", "pattern": "^#[0-9a-f]{6}$"}


def compact(data: Any) -> str:
    return json.dumps(data, separators=(",", ":"))


def form(fields: Schema) -> Schema:
    return {"type": "object", "properties": fields, "required": list(fields)}


def listed(items: Schema, least: int, most: int) -> Schema:
    return {"type": "array", "items": items, "minItems": least, "maxItems": most}


def whole(least: int, most: int) -> Schema:
    return {"type": "integer", "minimum": least, "maximum": most}


def text(most: int) -> Schema:
    return {"type": "string", "maxLength": most}


def choices(schema: Any, prompt: str, field: str = "") -> dict[str, list[str]]:
    """The lists of choices on a form that its prompt doesn't give in full, by field.

    A model that doesn't know them starts a word of its own and is forced into whichever choice
    begins the same: "an orange box" became "anvil", for everything it was shown.
    """
    out: dict[str, list[str]] = {}
    if isinstance(schema, list):
        parts = [choices(s, prompt, field) for s in schema]
    elif isinstance(schema, dict):
        every = [c for c in schema.get("enum", []) if isinstance(c, str)]
        parts = [{field: every}] if any(c not in prompt for c in every) else []
        for key, s in schema.items():
            fields = s if key == "properties" else {field: s}
            if key != "enum" and isinstance(s, dict | list):
                parts += [choices(v, prompt, k) for k, v in fields.items()]
    else:
        parts = []
    for part in parts:
        for k, v in part.items():
            out[k] = list(dict.fromkeys([*out.get(k, []), *v]))
    return out


@dataclass
class Desk:
    """What every call needs: the model, where it is logged, and what all the work is for."""

    client: ModelClient
    log: EventLog
    about: str  # the project and the look it wants; every prompt starts with it
    model: str = SMART_MODEL
    advice: str = ""  # what the coach found to help this team
    heard: list[str] | None = None  # what the agents wrote, for whoever looks into a mistake

    def ask(
        self,
        agent: str,
        prompt: str,
        schema: Schema,
        max_tokens: int,
        picture: bytes | None = None,
        log: EventLog | None = None,
    ) -> dict[str, Any] | None:
        """The reply as JSON, or None when it was cut off before the JSON was complete."""
        if left := choices(schema, prompt):
            listing = "\n".join(f"- {k}: {', '.join(v)}" for k, v in left.items())
            prompt = f"{prompt}\nChoices on the form:\n{listing}"
        told = f"{self.advice}\n" if self.advice else ""
        msg: ChatMessage = {"role": "user", "content": f"{self.about}\n{told}{prompt}"}
        if picture is not None:
            msg["images"] = [base64.b64encode(picture).decode()]
        out: Completion = acting(self.client, agent).chat(
            self.model, [msg], max_tokens=max_tokens, temperature=0.4, schema=schema
        )
        (log or self.log).emit(
            "model.call",
            agent=agent,
            model=self.model,
            latency_ms=out.latency_ms,
            load_ms=out.load_ms,
            tokens_in=out.tokens_in,
            tokens_out=out.tokens_out,
            truncated=out.truncated,
        )
        said = strip_thinking(out.text)
        if self.heard is not None:
            self.heard.append(f"{agent} wrote: {said}")
        try:
            reply = json.loads(said[said.find("{") : said.rfind("}") + 1])
        except ValueError:
            return None
        return reply if isinstance(reply, dict) else None


class Review(BaseModel):
    send_up: bool
    feedback: str = ""  # for whoever made it
    report: str = ""  # one line for whoever ordered it


@dataclass(frozen=True)
class Outcome[Draft, Result]:
    result: Result | None  # what the lead sent up
    draft: Draft | None  # the draft it came from, or the last one
    drafts: int
    report: str


DRAFTS = 5  # most drafts for one job
SEND_BACKS = 2  # times a lead may ask for changes; still not good enough is not good enough


def produce[Draft, Result](
    make: Callable[[str, Draft | None], Draft | None],
    check: Callable[[Draft], tuple[Result | None, str]],
    judge: Callable[[Draft, Result, str], Review],
    note: Callable[[str, int, str, Draft | None], None],
    feedback: str = "",
) -> Outcome[Draft, Result]:
    """Drafts until a lead is content. `make` gets the feedback and the draft it is about.
    `check` is code: what it refuses goes straight back, so no one else spends time on it.
    `judge` also gets what it asked for last time, so it doesn't now ask for the opposite."""
    last: Draft | None = None
    returned = 0
    why = asked = ""
    for k in range(1, DRAFTS + 1):
        draft = make(feedback, last)
        note("proposed", k, "", draft)
        result: Result | None = None
        if draft is None:
            why = "the reply was cut off: use fewer, simpler steps"
        else:
            result, why = check(draft)
        if draft is None or result is None:
            feedback, last = f"It was refused: {why}. Fix that.", draft or last
            if asked:
                feedback += f" You had also been asked: {asked}"
            note("rejected", k, why, draft)
            continue
        said = judge(draft, result, asked)
        if said.send_up:
            note("accepted", k, said.report, draft)
            return Outcome(result, draft, k, said.report)
        why = asked = said.feedback
        returned += 1
        note("returned", k, why, draft)
        if returned > SEND_BACKS:
            return Outcome(None, draft, k, f"not good enough after {k} drafts: {why}")
        feedback, last = f"The review says: {why}", draft
    return Outcome(None, last, DRAFTS, f"no usable draft in {DRAFTS} tries: {why}")


def fitting(
    desk: Desk,
    agent: str,
    prompt: Callable[[int], str],
    fields: dict[str, Any],
    tokens: int,
    rooms: tuple[int, ...],
) -> dict[str, Any] | None:
    """Asks with as much as fits: `prompt` is made for each of these
    sizes until there is an answer that isn't cut off."""
    for room in rooms[:-1]:
        with contextlib.suppress(TooLong):  # a long prompt also leaves less room for the answer
            if (said := desk.ask(agent, prompt(room), fields, tokens)) is not None:
                return said
    return desk.ask(agent, prompt(rooms[-1]), fields, tokens)
