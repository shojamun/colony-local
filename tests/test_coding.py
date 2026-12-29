"""The code tool every agent has, and the jail its scripts run in."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from colony import sandbox
from colony.coding import CodingClient, about_colony, acting
from colony.logs import EventLog
from colony.models import ChatMessage, Completion
from colony.policy import Action, allowed
from colony.sandbox import check_code, run_python
from colony.schemas import Role
from colony.studio.pixels import write_png

FORM = {"type": "object", "properties": {"answer": {"type": "integer"}}, "required": ["answer"]}


class Model:
    def __init__(self, *replies: str, truncated: bool = False) -> None:
        self.replies, self.truncated = list(replies), truncated
        self.asked: list[list[ChatMessage]] = []
        self.schemas: list[Any] = []

    def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 512,
        temperature: float = 0.0,
        schema: dict[str, Any] | None = None,
    ) -> Completion:
        self.asked.append(list(messages))
        self.schemas.append(schema)
        cut = self.truncated and len(self.asked) == 1
        return Completion(self.replies.pop(0), model, 10, 5, 100, truncated=cut)


def script(code: str) -> str:
    return json.dumps({"run_python": code})


def ask(model: Model, log: EventLog, schema: Any = FORM, **names: Any) -> Completion:
    client = CodingClient(model, log, {k: (k, lambda v=v: v) for k, v in names.items()})
    msgs: list[ChatMessage] = [{"role": "user", "content": "How many?"}]
    return acting(client, Role.MANAGER).chat("m", msgs, max_tokens=50, schema=schema)


# --- the tool ---------------------------------------------------------------------------------


def test_an_agent_runs_a_script_and_answers_with_what_it_saw(log: EventLog) -> None:
    model = Model(script("sum(numbers)"), '{"answer": 6}')
    out = ask(model, log, numbers=[1, 2, 3])
    assert out.text == '{"answer": 6}' and (out.tokens_in, out.latency_ms) == (20, 200)
    assert "`numbers`" in model.asked[0][0]["content"]
    assert "Your script printed:\n6" in model.asked[1][-1]["content"]
    before, ran, after = [json.loads(line) for line in log.path.read_text("utf-8").splitlines()]
    assert before["event"] == after["event"] == "model.started"
    assert (ran["event"], ran["agent"], ran["ok"]) == ("code.ran", "manager", True)


def test_a_script_can_measure_the_picture_the_agent_sees(log: EventLog) -> None:
    png = write_png([[(200, 0, 0, 255), (0, 0, 9, 255)]])
    model = Model(script("[len(picture), picture[0]]"), '{"answer": 1}')
    client = acting(CodingClient(model, log), Role.ART_DIRECTOR)
    seen = base64.b64encode(png).decode()
    client.chat("m", [{"role": "user", "content": "?", "images": [seen]}], schema=FORM)
    assert "[1, [[200, 0, 0], [0, 0, 9]]]" in model.asked[1][-1]["content"]


def test_the_offer_shows_both_ways_to_reply(log: EventLog) -> None:
    """Shown only the script's, the model wrote one for 7 + 5."""
    model = Model('{"answer": 1}', "one")
    ask(model, log)
    asked = model.asked[0][0]["content"]
    assert asked.index('{"answer": ...}') < asked.index('{"run_python":')
    ask(model, log, schema=None)
    assert "answer now, as asked" in model.asked[1][0]["content"]


def test_an_agent_that_needs_no_code_answers_in_one_call(log: EventLog) -> None:
    model = Model('{"answer": 1}')
    assert ask(model, log).text == '{"answer": 1}'
    assert model.schemas[0]["anyOf"][0] == FORM  # it may still answer on the form


@pytest.mark.parametrize("second", [script("1"), script("2")])  # the same one, or another
def test_scripts_run_out_and_then_it_has_to_answer(log: EventLog, second: str) -> None:
    replies = [script("1"), second, '{"answer": 2}']
    model = Model(*replies)
    assert ask(model, log).text == '{"answer": 2}'
    assert model.schemas[-1] == FORM  # nothing but the answer fits any more
    assert "run_python" not in model.asked[-1][0]["content"]


def test_plain_replies_can_carry_a_script_too(log: EventLog) -> None:
    model = Model("<run_python>\n```python\nprint(2 + 2)\n```\n</run_python>", "four")
    assert ask(model, log, schema=None).text == "four"
    assert "printed:\n4" in model.asked[1][-1]["content"]


def test_a_script_that_was_cut_off_never_runs(log: EventLog) -> None:
    model = Model('{"run_python": "print(1', '{"answer": 1}', truncated=True)
    assert ask(model, log).text == '{"answer": 1}'
    assert "cut off" in model.asked[1][-1]["content"] and "code.ran" not in log.path.read_text(
        "utf-8"
    )


def test_nobody_in_particular_gets_no_tool(log: EventLog) -> None:
    model = Model(script("1"))
    CodingClient(model, log).chat("m", [{"role": "user", "content": "hi"}], schema=FORM)
    assert model.schemas == [FORM] and model.asked[0][0]["content"] == "hi"


def test_scripts_can_read_the_log_and_the_source(log: EventLog, tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    log.emit("job.done")
    names = {k: get() for k, (_, get) in about_colony(log, tmp_path).items()}
    source = "print(project['a.py'].strip(), [e['event'] for e in events])"
    assert run_python(Role.EFFICIENCY, source, names).output == "x = 1 ['job.done']"


def test_every_agent_may_run_scripts() -> None:
    assert all(allowed(role, Action.RUN_SCRIPT) for role in Role)


def test_every_model_call_says_which_agent_is_acting() -> None:
    """A call without a role gets no tool, so a new agent would silently go without."""
    src = Path(sandbox.__file__).parent
    fine = {
        "coding.py",
        "models.py",
        "gpu.py",
        "turns.py",
        "evals.py",
    }  # clients around clients, and tests
    bare = [
        f"{p.name}: {line.strip()}"
        for p in src.rglob("*.py")
        for line in p.read_text("utf-8").splitlines()
        if ".chat(" in line and "acting(" not in line and p.name not in fine
    ]
    assert bare == []


# --- the jail ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        'import dataclasses\ndataclasses.sys.modules["os"]',
        "from dataclasses import sys",
        "from random import _os",
        "f = eval\nf('1')",
        "import operator\noperator.attrgetter('__globals__')",
        "import json\njson.codecs.open('x')",
        "import typing\ntyping.get_type_hints",
        "(x for x in ()).gi_frame.f_builtins",
        "match print:\n    case object(__self__=b):\n        b",
    ],
)
def test_known_ways_around_the_check_are_refused(source: str) -> None:
    assert check_code(source) and check_code(source, sandbox.TOOL_IMPORTS)


def test_ordinary_code_is_not_refused() -> None:
    source = """
from __future__ import annotations
import copy_free, json
"""
    assert check_code(source) == ["import not allowed: copy_free"]
    source = """
from collections import Counter, namedtuple
from dataclasses import dataclass
from datetime import datetime
import statistics
@dataclass
class A:
    x: int
P = namedtuple("P", "a b")
input = [3, 1].copy()
print(P(1, 2).a, A(3), datetime.strptime("2026-01-02", "%Y-%m-%d").day, sorted(input))
print(Counter("aab").most_common(1), statistics.median([1, 5, 9]))
"""
    ran = run_python(Role.TESTER, source)
    assert ran.ok and ran.output == "1 A(x=3) 2 [1, 3]\n[('a', 2)] 5"


OS = "import dataclasses\no = dataclasses.sys.modules['os']\n"


@pytest.mark.parametrize(
    "source",
    [
        "import os",
        OS + "o.system('echo hi')",
        OS + "o.listdir('.')",
        OS + "o.open('escaped.txt', o.O_CREAT | o.O_WRONLY)",
        OS + "o.kill(o.getpid(), 9)",
        OS + "import dataclasses\ndataclasses.sys.modules['io'].open(o.devnull)",
    ],
)
def test_the_jail_holds_when_the_check_is_fooled(
    source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox, "check_code", lambda *_: [])
    ran = run_python(Role.EXECUTOR, source)
    assert not ran.ok and "not allowed" in ran.output


def test_the_operating_system_holds_when_python_is_fooled(tmp_path: Path) -> None:
    """Only the last layer: no check, no audit hook."""
    attempt = """
import os, subprocess, sys
sys.path.insert(0, sys.argv[1])
import jail
jail.confine()
for name, go in {
    "write": lambda: os.write(os.open(sys.argv[2], os.O_CREAT | os.O_WRONLY), b"x"),
    "start": lambda: subprocess.run([sys.executable, "-c", ""], check=True),
    "memory": lambda: bytearray(2 * jail.MEMORY),
}.items():
    try:
        go()
        print(name, "got through")
    except (OSError, MemoryError, subprocess.SubprocessError):
        print(name, "refused")
"""
    python = getattr(sys, "_base_executable", None) or sys.executable
    argv = [python, "-I", "-c", attempt, str(Path(sandbox.__file__).parent)]
    out = subprocess.run(
        [*argv, str(tmp_path / "escaped.txt")], capture_output=True, text=True, check=False
    )
    assert out.stdout.split("\n")[:3] == ["write refused", "start refused", "memory refused"], out
    made = tmp_path / "escaped.txt"
    assert not made.exists() or made.read_text() == ""


def test_a_script_that_never_ends_is_stopped() -> None:
    assert "stopped after" in run_python(Role.TESTER, "while True:\n    pass", timeout_s=1).output


def test_a_mistake_is_explained_with_its_line() -> None:
    ran = run_python(Role.TESTER, "x = 1\nprint(x)\nx / 0")
    assert not ran.ok and ran.output == "1\n\nZeroDivisionError on line 3: division by zero"
