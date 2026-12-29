"""Work side by side takes turns with the models, and does nothing else differently."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from functools import partial

import pytest

from colony.models import ChatMessage, Completion
from colony.turns import TurnClient, Turns

A, B = "gemma", "qwen"


class Card:
    """A graphics card that holds one model, and says when that isn't respected."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.now: list[str] = []
        self.order: list[str] = []
        self.by: dict[str, list[str]] = {}
        self.most = 0

    def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
        who = messages[0]["content"]
        with self.lock:
            assert set(self.now) <= {model}
            self.now.append(model)
            self.most = max(self.most, len(self.now))
            self.order.append(model)
            self.by.setdefault(who, []).append(model)
        time.sleep(0.002)
        with self.lock:
            self.now.remove(model)
        if model == "broken":
            raise RuntimeError("no")
        return Completion("", model, 1, 1, 1)

    def loads(self) -> int:
        return 1 + sum(a != b for a, b in zip(self.order, self.order[1:], strict=False))


def case(client: TurnClient, name: str, calls: list[str]) -> str:
    for model in calls:
        client.chat(model, [{"role": "user", "content": name}])
        time.sleep(0.001)  # its tests run
    return name


# as the code team works: right at once, right at the second try, and repaired
PLANS = {"c0": [A, A, B], "c1": [A, A, B, A], "c2": [A, A, B, A, B, A, B], "c3": [A]}


def work(client: TurnClient) -> list[Callable[[], str]]:
    return [partial(case, client, name, calls) for name, calls in PLANS.items()]


def test_each_case_makes_the_same_calls_with_fewer_loads() -> None:
    alone, together = Card(), Card()
    for piece in work(TurnClient(alone, Turns())):
        piece()
    turns = Turns()
    assert turns.side_by_side(work(TurnClient(together, turns))) == list(PLANS)
    assert together.by == alone.by == PLANS
    assert together.loads() == 6 < alone.loads()  # as many as the longest case needs
    assert together.most == 2


def test_a_case_that_breaks_holds_nobody_up() -> None:
    card, turns = Card(), Turns()
    client = TurnClient(card, turns)
    with pytest.raises(RuntimeError):
        turns.side_by_side([*work(client), lambda: case(client, "bad", [A, "broken"])])
    assert {k: v for k, v in card.by.items() if k != "bad"} == PLANS
    assert turns.side_by_side(work(client)) == list(PLANS)  # and it can go on


def test_without_others_nobody_waits() -> None:
    client = TurnClient(Card(), Turns())
    assert client.turns.side_by_side([lambda: case(client, "x", [A, B])]) == ["x"]
