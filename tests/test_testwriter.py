"""The test writer: cases that can run, and code to judge them by."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from colony.logs import EventLog
from colony.models import ChatMessage, Completion
from colony.sandbox import run_pytest
from colony.studio.desk import Desk
from colony.testwriter import Case, disproved, functions, literal, render, results, write

SPEC = "def double(s: str) -> str\ndef half(n: int) -> int\n- half raises ValueError for odd n"


class Says:
    def __init__(self, *replies: dict[str, object]) -> None:
        self.replies, self.asked = list(replies), list[str]()

    def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
        self.asked.append(messages[0]["content"])
        return Completion(json.dumps(self.replies.pop(0)), model, 1, 1, 1)


def case(call: str, gives: str = "", raises: str = "") -> dict[str, object]:
    return {"rule": "", "call": call, "gives": gives, "raises": raises}


def test_cases_are_read_as_they_were_meant_and_what_cannot_run_is_left_out(log: EventLog) -> None:
    says = Says(
        {
            "cases": [
                case("text.double('ab')", "abab"),  # the module's name, and text without quotes
                case("half(3)", raises="ValueError"),
                case("half( 4 )", " 2 "),
                case("open('secret')", "1"),
                case("half(open('x'))", "1"),
                case("len('abc')", "3"),  # tests nothing of ours
                case("half(", "1"),
                case("half(-2)", raises="TypeError"),  # the spec names no such error
            ]
        }
    )
    assert write(Desk(says, log, ""), "text", SPEC) == [
        Case("double('ab')", "'abab'"),
        Case("half(3)", "", "ValueError"),
        Case("half( 4 )", "2"),
    ]


def test_the_rendered_tests_run(tmp_path: Path) -> None:
    cases = [Case("half(4)", "2"), Case("half(3)", "", "ValueError"), Case("half(8)", "5")]
    (tmp_path / "test_m.py").write_text(render("m", cases), encoding="utf-8")
    (tmp_path / "m.py").write_text("def half(n):\n    return n // 2\n", encoding="utf-8")
    run = run_pytest(tmp_path)
    assert (run.passed, run.failed) == (1, 2)


def test_a_case_is_disproved_by_two_models_whose_code_gives_the_same() -> None:
    cases = [
        Case("half(4)", "3"),
        Case("half(3)", "7"),
        Case("half('a')", "1"),
        Case("half(8)", "4"),
    ]
    one = "def half(n):\n    return n // 2\n"
    two = "def half(n):\n    if n % 2: raise ValueError(n)\n    return int(n / 2)\n"
    assert results(one, cases) == ["2", "1", "TypeError", "4"]
    # not half(3), where they differ, nor half('a'), where both just crash
    assert disproved([("a", one), ("b", two)], cases) == cases[:1]
    assert disproved([("a", one), ("a", two)], cases) == []  # one model repeats its mistakes
    assert disproved([("a", one), ("b", "import os")], cases) == []


@pytest.mark.parametrize(
    ("said", "returns", "meant"),
    [
        ("500", "int", "500"),
        ("500", "str", "'500'"),
        ("'a b'", "str", "'a b'"),
        ("[['a', 2]]", "list[tuple[str, int]]", "[('a', 2)]"),
        ("{'a': 1}", "dict[str, int]", "{'a': 1}"),
        ("[]", "list[int]", "[]"),
        ("2.5", "float", "2.5"),
        ("['a', 2]", "list[tuple[str, int]]", None),
        (",[(500,)],", "int", None),
        ("True", "int", None),
        ("(1, 2, 3)", "tuple[int, int]", None),
    ],
)
def test_a_result_has_the_type_the_function_returns(
    said: str, returns: str, meant: str | None
) -> None:
    kind = functions(f"def f() -> {returns}")["f"]
    if meant is not None:
        assert literal(said, kind) == meant
    else:
        with pytest.raises(ValueError):
            literal(said, kind)
