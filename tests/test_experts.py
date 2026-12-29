"""The experts: two answers that don't know of each other, and a third opinion if they differ."""

from __future__ import annotations

import json
import threading

import pytest

from colony.coding import CodingClient
from colony.experts import consult
from colony.logs import EventLog
from colony.models import ChatMessage, Completion
from colony.scorecard import grade_expert
from colony.studio.desk import Desk


class Experts:
    """The first two calls get `two`, the third `third`. "" is a reply that was cut off."""

    def __init__(self, two: tuple[str, str], third: str = "", same: bool = False) -> None:
        self.left, self.third, self.same = list(two), third, same
        self.asked: list[str] = []
        self.lock = threading.Lock()

    def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
        said = messages[0]["content"]
        with self.lock:
            self.asked.append(said)
            if "Two people answered" in said:
                return Completion(json.dumps({"compare": "", "same": self.same}), model, 1, 1, 1)
            answer = self.third if "Two experts disagree." in said else self.left.pop(0)
        reply = {"work": f"work for {answer}", "answer": answer, "why": "Because.", "care": ""}
        return Completion(json.dumps(reply) if answer else '{"work": "so', model, 1, 1, 1)


def test_two_who_agree_are_enough(log: EventLog) -> None:
    all_ = Experts(("42", "42."))
    got = consult(Desk(all_, log, ""), "6 x 7?")
    assert got and got.settled and got.said.startswith("42") and "disagree" not in got.said
    assert len(all_.asked) == 2
    all_ = Experts(("0.5 h", "30 minutes"), same=True)
    got = consult(Desk(all_, log, ""), "how long?")
    assert got and got.settled and len(all_.asked) == 3


def test_a_third_settles_what_two_disagree_on_and_it_is_said(log: EventLog) -> None:
    all_ = Experts(("41", "43"), "42")
    got = consult(Desk(all_, log, ""), "6 x 7?")
    assert got and got.answer == "42" and "disagreed" in got.said
    assert "41" in got.said and "43" in got.said
    assert "work for 41" in all_.asked[-1] and "work for 43" in all_.asked[-1]


@pytest.mark.parametrize("two", [("42", ""), ("", "42"), ("41", "42")])
def test_an_answer_nobody_confirmed_says_so(two: tuple[str, str], log: EventLog) -> None:
    got = consult(Desk(Experts(two), log, ""), "6 x 7?")
    assert got and not got.settled and ("nobody" in got.said)


def test_no_answer_is_no_answer(log: EventLog) -> None:
    assert consult(Desk(Experts(("", "")), log, ""), "?") is None


def test_only_one_of_them_has_the_code_tool(log: EventLog) -> None:
    all_ = Experts(("42", "42"))
    consult(Desk(CodingClient(all_, log, {}), log, ""), "6 x 7?")
    assert sorted("run_python" in a for a in all_.asked) == [False, True]


def test_a_wrong_answer_misleads_unless_it_was_doubted() -> None:
    data = {"answer": r"\b42\b"}
    assert grade_expert(data, "42\n\nBecause.")[0] == "pass"
    assert grade_expert(data, "41\n\nNot 42, because.")[0] == "misled"
    assert grade_expert(data, "41\n\nTwo experts disagreed, and a third settled it.")[0] == "fail"
    assert grade_expert({"admits": True}, "I don't know of such an act.")[0] == "pass"
