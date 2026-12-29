"""Rewriting what agents are told: what a rewrite may never do, and how it reaches the source."""

from __future__ import annotations

from pathlib import Path

import pytest

from colony import crew
from colony import prompting as p
from colony.coach import UNITS
from colony.store import Store

OLD = """You lead the {team} team.
- gets: what they will have at the end
- number: how many they ask for. If they don't say, choose 3 to 6"""
TESTS = [
    "Draw a chess set with every piece, and raise an error in case of a bad value",
    "How far away is the Moon from the Earth?",
]


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        ("{team}", "art", "exactly these placeholders: {team}"),
        ("{team}", "{team} {more}", "exactly these placeholders"),
        ("{team}", "{team", "brace"),
        ("- gets: what", "What", "fields of the form: gets"),
        ("3 to 6", "3 to 6. " + "Think well about it. " * 12, "characters"),
        ("3 to 6", "3 \\to 6", "backslashes"),
        ("3 to 6", "3 to  6", "nothing changed"),
        ("3 to 6", "3 (draw a chess set with six)", "test requests"),
        ("3 to 6", "3 for chess", "or none: chess"),
        ("choose 3 to 6", "choose 2 to 4", ""),
        # refused, the coach lost its three best ideas for the code team
        ("3 to 6", "3. In case none raise it, work out each step first", ""),
    ],
)
def test_what_a_rewrite_may_not_do(old: str, new: str, why: str) -> None:
    said = p.checked(OLD, OLD.replace(old, new), TESTS)
    assert (why in said) if why else said == ""


@pytest.mark.parametrize("name", [n for u in UNITS for n in u.prompts])
def test_every_prompt_can_be_rewritten_in_its_file(name: str) -> None:
    """Also a guard for the list: a prompt that moves must move there too."""
    prompt = p.Prompt(name)
    src = Path(p.__file__).parent / prompt.path
    new = prompt.now() + "\nThis is new."
    made = p.splice(src.read_text("utf-8"), prompt.constant, prompt.now(), new)
    assert made.replace("\nThis is new.", "") == src.read_text("utf-8")


def test_a_prompt_that_changed_since_is_left_alone() -> None:
    with pytest.raises(ValueError, match="isn't the text that was tested"):
        p.splice('_A = """now"""\n', "_A", "before", "after")


def test_the_new_text_is_in_force_for_one_case_only() -> None:
    before = crew._SPLIT
    with pytest.raises(RuntimeError), p.wearing("crew._SPLIT", "new"):
        assert crew._SPLIT == "new"
        raise RuntimeError
    assert before == crew._SPLIT


def test_lines_fit_the_source_and_untouched_ones_stay() -> None:
    long = "- number: " + "as many as they name " * 8
    made = p._wrapped(f"{OLD}\n{long}", OLD)
    assert made.startswith(OLD) and max(map(len, made.split("\n"))) <= p.WIDTH
    assert " ".join(made.split()) == " ".join(f"{OLD} {long}".split())


def test_what_was_proven_is_kept(store: Store) -> None:
    it = p.Proven("crew._SPLIT", "a", "b", "5 better", ["x: fail -> pass"], 1.0)
    p.keep(store, "ai-1", it)
    assert p.proven(store, "ai-1") == it and p.proven(store, "ai-2") is None
