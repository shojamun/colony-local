"""The experts: questions to think about, in math, science, health, law and logic.

answer   two work on it at the same time and don't see each other: one reasons it out, one also
         has the code tool. They go wrong on different questions
compare  do both say the same? Then that is the answer
settle   if not, a third sees both workings, looks for the mistake and decides. The answer then
         says that they disagreed, and on what

Nothing is looked up here: what depends on a source is research.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any

from colony.coding import without_code
from colony.studio.desk import Desk, form, text

ABOUT = "You are an expert who is careful and exact: in math, science, health, law and logic."
LONGEST = 3000  # tokens in a reply. One that needs more is mostly going round in circles

_RULES = """- work: think it through step by step. Check the result another way, and look for the
  usual mistake with this kind of question
- answer: only the answer, as short as possible. If it can't be answered as asked, say what is
  missing. If it is about something you don't know, or that may not exist, say that
- why: for whoever asked, the reasons in a few plain sentences, with the key steps of a sum
- care: what they must know before acting on it, or "". On health: the signs that need a doctor or
  an emergency number now. On law: which country or state this holds for, and what may change it"""

_ANSWER = """The question:
{want}

{rules}"""

_SAME = """Two people answered this question:
{want}

One: {a}
Two: {b}

Do both come to the same, for whoever asked? Go by the main point: yes or no, the number, the
choice, or the first thing on a list. Different words, units, rounding, extra detail or a longer
list are the same. Another number, choice or conclusion isn't."""

_SETTLE = """The question:
{want}

Two experts disagree.

One says: {a}
Their work: {a_work}

Two says: {b}
Their work: {b_work}

Find the step where they part and work out for yourself which is right, if either is.
{rules}"""


@dataclass(frozen=True)
class Opinion:
    answer: str
    settled: bool  # two came to it on their own, or the third was convinced
    said: str  # all of it, for whoever asked


def consult(desk: Desk, want: str) -> Opinion | None:
    """None if nobody got to an answer."""
    desk = replace(desk, about=ABOUT)
    prompt = _ANSWER.format(want=want, rules=_RULES)
    fields = {"work": text(6000), "answer": text(400), "why": text(1200), "care": text(500)}

    def ask(who: Desk, what: str = prompt) -> dict[str, Any] | None:
        got = who.ask("researcher", what, form(fields), LONGEST)
        return got if got and got["answer"].strip() else None

    reasons = replace(desk, client=without_code(desk.client))
    with ThreadPoolExecutor(2, thread_name_prefix="expert") as both:
        one, two = both.map(ask, (reasons, desk))
    if one and two:
        if _same(desk, want, one["answer"], two["answer"]):
            return Opinion(two["answer"], True, _in_words(two))
        third = ask(
            desk,
            _SETTLE.format(
                want=want, a=one["answer"], a_work=one["work"], b=two["answer"],
                b_work=two["work"], rules=_RULES,
            ),
        )  # fmt: skip
        others = f"One expert said: {one['answer']} Another: {two['answer']}"
        if third:
            note = f"Two experts disagreed, and a third settled it. {others}"
            return Opinion(third["answer"], True, _in_words(third, note))
        note = f"Two experts disagree, and nobody could settle it. {others}"
        return Opinion(two["answer"], False, _in_words(two, note))
    if only := one or two:
        note = "Only one expert got to an answer, so nobody has confirmed it."
        return Opinion(only["answer"], False, _in_words(only, note))
    return None


def _same(desk: Desk, want: str, a: str, b: str) -> bool:
    if a.strip(" .").casefold() == b.strip(" .").casefold():
        return True
    prompt = _SAME.format(want=want, a=a, b=b)
    fields = form({"compare": text(300), "same": {"type": "boolean"}})
    said = replace(desk, client=without_code(desk.client)).ask("quality", prompt, fields, 300)
    return bool(said and said["same"])


def _in_words(said: dict[str, Any], note: str = "") -> str:
    parts = [said["answer"], said["why"], said["care"], note]
    return "\n\n".join(p.strip() for p in parts if p.strip())
