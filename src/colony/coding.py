"""The code tool every agent has: write a Python script, see what it prints, then answer.

It sits around the model client. An agent says who it is with `acting(client, role)`, and from
then on may answer any request with a script first. Scripts run in `sandbox.run_python`: they
compute on what they are given and print; files, web and other programs are out of reach.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from colony.logs import EventLog, read_since
from colony.models import ChatMessage, Completion, ModelClient, strip_thinking
from colony.sandbox import Ran, run_python
from colony.schemas import Role
from colony.studio import pixels

RUNS = 2  # scripts per request
MOST_PIXELS = 2_000_000
MOST_BACK = 2000  # characters of output the model gets to see
RECENT_S, MOST_EVENTS = 7200, 4000
SCRIPT_TOKENS = 700  # room for a script where the answer itself is short

# It has to show both ways to reply. Shown only the script's, the model took it for the form it was
# asked to fill in, and wrote one for "what is 7 plus 5" and for every picture it judged.
_OFFER = """

There are two ways to reply. Normally, answer now{answer}
Only if the answer depends on an exact number or fact you would otherwise guess (counting many
things, sums of large numbers, dates, searching long data), first run a script: {how}
It is Python, standard library only (no PIL, numpy, files or web). You see what it print()s, and
then you answer. Judging, looking at pictures, planning, ideas and easy sums never need
one.{names}"""
Names = Mapping[str, tuple[str, Callable[[], Any]]]
_PICTURE = "the picture you see: a list of rows of [red, green, blue] pixels"
_RESULT = "Your script {how}:\n{output}\n\n{then}"
_TAG = re.compile(r"\A\s*<run_python>\s*(?:```\w*\n)?(.*?)(?:```)?\s*</run_python>", re.DOTALL)


@dataclass(frozen=True)
class CodingClient:
    """A model client whose agents can run code. Without a role it only passes calls on."""

    inner: ModelClient
    log: EventLog
    # what a script can look at, by variable name: (what it is, how to get it)
    names: Names = field(default_factory=dict)
    role: Role | None = None
    tool: bool = True

    def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 512,
        temperature: float = 0.0,
        schema: dict[str, Any] | None = None,
    ) -> Completion:
        names = dict(self.names)
        if images := messages[-1].get("images"):
            names["picture"] = _PICTURE, lambda: _rows(images[0])

        def call(msgs: list[ChatMessage], tool: bool) -> Completion:
            if self.role is not None:  # `model.call` comes when it is over, for the numbers
                self.log.emit("model.started", agent=self.role.value, model=model)
            return self.inner.chat(
                model,
                msgs,
                max_tokens=max(max_tokens, SCRIPT_TOKENS) if tool else max_tokens,
                temperature=temperature,
                schema=_or_script(schema) if tool and schema else schema,
            )

        if self.role is None or not self.tool:
            return call(messages, False)
        asked = list(messages)
        last = asked[-1]
        asked[-1] = {**last, "content": last["content"] + _offer(schema, names)}
        out = call(asked, True)
        spent, done = [out], list[str]()
        for left in reversed(range(RUNS)):
            script = script_in(out.text, schema is not None)
            if script is None:
                break
            final = not left or script in done
            if script in done:
                ran, output = True, "the same as last time"
            elif out.truncated:
                ran, output = False, "it was too long and was cut off"
            else:
                ran, output = self._run(script, names)
            done.append(script)
            then = "Answer now." if final else "Answer now, unless you need a different script."
            asked += [
                {"role": "assistant", "content": out.text},
                {
                    "role": "user",
                    "content": _RESULT.format(
                        how="printed" if ran else "failed", output=output, then=then
                    ),
                },
            ]
            # the last call is the plain request again, so its reply has to be the answer
            out = call([*messages, *asked[len(messages) :]] if final else asked, not final)
            spent.append(out)
            if final:
                break
        return replace(
            out,
            tokens_in=sum(c.tokens_in for c in spent),
            tokens_out=sum(c.tokens_out for c in spent),
            latency_ms=sum(c.latency_ms for c in spent),
            load_ms=sum(c.load_ms for c in spent),
            gen_ms=sum(c.gen_ms for c in spent),
        )

    def _run(self, script: str, names: Names) -> tuple[bool, str]:
        assert self.role is not None
        try:
            used = {k: get() for k, (_, get) in names.items() if re.search(rf"\b{k}\b", script)}
            ran = run_python(self.role, script, used)
        except (OSError, ValueError) as e:  # what it wanted to look at can't be read
            ran = Ran(False, f"not run: {e}")
        output = ran.output or "nothing. Call your function and print() its result."
        if len(output) > MOST_BACK:
            output = output[:MOST_BACK] + "\n[cut off]"
        self.log.emit(
            "code.ran",
            level="info" if ran.ok else "warn",
            agent=self.role.value,
            ok=ran.ok,
            script=script[:1500],
            output=output[:500],
        )
        return ran.ok, output


def _offer(schema: dict[str, Any] | None, names: Names) -> str:
    if schema is None:
        answer, how = ", as asked.", "<run_python>your script</run_python>"
    else:
        fields = ", ".join(f'"{k}": ...' for k in schema.get("properties", {}))
        answer, how = f": {{{fields}}}", '{"run_python": "your script"}'
    have = "; ".join(f"`{k}` is {what}" for k, (what, _) in names.items())
    can = f"\nA script can use: {have}." if have else ""
    return _OFFER.format(answer=answer, how=how, names=can)


def _rows(image: str) -> list[list[list[int]]]:
    px = pixels.read_png(base64.b64decode(image), most=MOST_PIXELS)
    return [[[*p[:3]] for p in row] for row in px]


def acting(client: ModelClient, role: Role | str) -> ModelClient:
    """The same client, with the code tool in this agent's hands if there is one."""
    return replace(client, role=Role(role)) if isinstance(client, CodingClient) else client


def without_code(client: ModelClient) -> ModelClient:
    """The same client with the code tool taken away, for work on what strangers wrote."""
    return replace(client, tool=False) if isinstance(client, CodingClient) else client


def about_colony(log: EventLog, src: Path) -> dict[str, tuple[str, Callable[[], Any]]]:
    """What scripts of Colony's own agents can look at."""

    def events() -> list[dict[str, Any]]:
        return [dict(e) for e in read_since(log.path, log.clock() - RECENT_S)][-MOST_EVENTS:]

    def project() -> dict[str, str]:
        return {p.relative_to(src).as_posix(): p.read_text("utf-8") for p in src.rglob("*.py")}

    return {
        "events": ('Colony\'s last 2 hours of log: dicts with "ts", "event", "agent" etc.', events),
        "project": ("Colony's own source code: a dict from path to text", project),
    }


def _or_script(schema: dict[str, Any]) -> dict[str, Any]:
    script = {
        "type": "object",
        "properties": {"run_python": {"type": "string"}},
        "required": ["run_python"],
        "additionalProperties": False,
    }
    return {"anyOf": [schema, script]}


def script_in(text: str, form: bool) -> str | None:
    """The script, if the reply is one."""
    said = strip_thinking(text)
    if not form:
        m = _TAG.match(said)
        return m.group(1).strip() if m else said if said.startswith("<run_python>") else None
    if not re.match(r'\{\s*"run_python"', said):
        return None
    try:
        return str(json.loads(said)["run_python"])
    except ValueError:
        return said  # cut off
