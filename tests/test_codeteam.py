"""The code team: a request in, a tested module out, and never a guess passed off as tested."""

from __future__ import annotations

import json
from pathlib import Path

from colony.codeteam import CodeTeam
from colony.logs import EventLog
from colony.models import ChatMessage, Completion
from colony.store import Store
from colony.studio.desk import Desk

GOOD = "def half(n: int) -> int:\n    if n % 2:\n        raise ValueError(n)\n    return n // 2\n"
BRIEF = {
    "module": "halves",
    "functions": ["def half(n: int) -> int"],
    "rules": ["half of n", "ValueError for odd n"],
    "assumed": "",
    "possible": "yes",
    "why_not": "",
}
CASES = {"half(2)": "1", "half(4)": "2", "half(6)": "3", "half(8)": "4", "half(0)": "0"}


def _case(call: str, gives: str) -> dict[str, str]:
    return {"rule": "", "call": call, "gives": gives, "raises": ""}


class Team:
    """Everyone on it: replies by what is asked."""

    def __init__(self, brief: dict[str, object], cases: dict[str, str], *code: str) -> None:
        self.brief, self.cases, self.code = brief, cases, list(code)
        self.builds: list[str] = []

    def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
        said = messages[0]["content"]
        if "You lead a team" in said:
            reply = json.dumps(self.brief)
        elif "You write acceptance tests" in said:
            reply = json.dumps({"cases": [_case(c, g) for c, g in self.cases.items()]})
        elif "You are the executor" in said:
            self.builds.append("\n".join(m["content"] for m in messages[1:]))
            reply = f"```python\n{self.code[0] if len(self.code) == 1 else self.code.pop(0)}```"
        else:
            reply = "Look at the rules again."
        return Completion(reply, model, 1, 1, 1)


def team(tmp_path: Path, store: Store, log: EventLog, all_: Team) -> CodeTeam:
    return CodeTeam(Desk(all_, log, "", "usual"), "other", store, tmp_path / "ws")


def test_a_request_becomes_a_module_with_its_tests(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    got = team(tmp_path, store, log, Team(BRIEF, CASES, GOOD)).build(
        "halve numbers", tmp_path / "o"
    )
    assert got.ok, got.said
    assert [f.name for f in got.files] == ["halves.py", "test_halves.py"]
    assert "passes 5 tests" in got.said
    assert (tmp_path / "o" / "halves.py").read_text("utf-8").startswith("def half")


def test_a_test_two_versions_fail_alike_is_wrong_and_nobody_is_told_to_meet_it(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    everyone = Team(BRIEF, {**CASES, "half(10)": "6"}, GOOD)
    got = team(tmp_path, store, log, everyone).build("halve", tmp_path / "o")
    assert got.ok, got.said
    assert "passes 5 tests" in got.said and "half(10) should be 6" in got.said
    assert "half(10)" not in (tmp_path / "o" / "test_halves.py").read_text("utf-8")
    assert len(everyone.builds) == 2 and not any("half(10)" in b for b in everyone.builds)


def test_a_test_two_versions_fail_differently_stands(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    seven, itself = (f"def half(n: int) -> int:\n    return {x}\n" for x in ("7", "n + 9"))
    everyone = Team(BRIEF, CASES, seven, itself, GOOD)
    got = team(tmp_path, store, log, everyone).build("halve", tmp_path / "o")
    assert got.ok, got.said
    assert "passes 5 tests" in got.said and "Check these" not in got.said


def test_what_a_repair_still_gets_wrong_can_disprove_a_test_too(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    odd = "def half(n: int) -> int:\n    return n + 9\n"
    # the second version is no help, but every repair of it gives half(10) as the first did
    everyone = Team(BRIEF, {**CASES, "half(10)": "6"}, GOOD, odd, GOOD)
    got = team(tmp_path, store, log, everyone).build("halve", tmp_path / "o")
    assert got.ok, got.said
    assert "half(10) should be 6" in got.said


def test_it_says_so_when_it_cannot(tmp_path: Path, store: Store, log: EventLog) -> None:
    def said(brief: dict[str, object], cases: dict[str, str], code: str = GOOD) -> str:
        got = team(tmp_path, store, log, Team(brief, cases, code)).build("x", tmp_path / "o")
        assert not got.ok and not got.files and not (tmp_path / "o").exists()
        return got.said

    assert "needs a window" in said(
        {**BRIEF, "possible": "no", "why_not": "it needs a window"}, CASES
    )
    assert "not a def line" in said({**BRIEF, "functions": ["import os"]}, CASES)
    assert "only 1 usable tests" in said(BRIEF, {"half(2)": "1"})
    assert "no version passed" in said(BRIEF, CASES, "nonsense(")


def test_the_model_that_wrote_the_tests_builds_only_if_the_other_cannot_and_it_is_said(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    class Two(Team):
        able = "other"
        used: tuple[str, ...] = ()

        def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
            if "You are the executor" in messages[0]["content"]:
                self.used = (*self.used, model)
            self.code = [GOOD if model == self.able else "def half(n: int) -> int:\n    return 7\n"]
            return super().chat(model, messages, **kw)

    both = Two(BRIEF, CASES, GOOD)
    got = team(tmp_path, store, log, both).build("halve", tmp_path / "o")
    assert got.ok and both.used == ("other",) and "One model wrote both" not in got.said
    both.able, both.used = "usual", ()
    got = team(tmp_path, store, log, both).build("halve", tmp_path / "o2")
    assert got.ok and both.used == ("other", "usual") and "One model wrote both" in got.said
