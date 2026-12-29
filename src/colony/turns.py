"""Work side by side that takes turns with the models.

Two models that don't fit on the card together are loaded again at every change, 25 s each. The
code team changes on almost every case, so testing it one case at a time spent a third of its
time on that. Here several cases run at once, and calls go through for one model until every case
waits for another. Each case still makes the same calls in the same order: only the waiting moves.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from colony.crew import AT_ONCE
from colony.models import ChatMessage, Completion, ModelClient


@dataclass
class Turns:
    most: int = AT_ONCE  # calls at once
    model: str = ""  # whose turn it is
    _changed: threading.Condition = field(default_factory=threading.Condition)
    _working: int = 0  # pieces of work not done yet, whatever they are doing
    _waiting: Counter[str] = field(default_factory=Counter)
    _calls: int = 0

    def side_by_side[T](self, work: list[Callable[[], T]]) -> list[T]:
        """The results in order. If a piece raises, so does this, once all have ended. A piece
        makes its calls one after the other."""
        if len(work) == 1:
            return [work[0]()]

        def one(piece: Callable[[], T]) -> T:
            try:
                return piece()
            finally:
                with self._changed:
                    self._working -= 1
                    self._changed.notify_all()

        self._working = len(work)
        with ThreadPoolExecutor(len(work), thread_name_prefix="case") as pool:
            return [f.result() for f in [pool.submit(one, w) for w in work]]

    @contextmanager
    def turn(self, model: str) -> Iterator[None]:
        with self._changed:
            if not self._working:  # nobody to take turns with
                free = True
            else:
                free = False
                self._waiting[model] += 1
                self._changed.notify_all()
                self._changed.wait_for(lambda: self._mine(model))
                self._waiting[model] -= 1
                self._calls += 1
        try:
            yield
        finally:
            if not free:
                with self._changed:
                    self._calls -= 1
                    self._changed.notify_all()

    def _mine(self, model: str) -> bool:
        stuck = not self._calls and not self._waiting[self.model]
        # who is running tests now may want the model that is loaded
        if stuck and self._waiting.total() == self._working:
            self.model = self._waiting.most_common(1)[0][0]
            self._changed.notify_all()
        return model == self.model and self._calls < self.most


@dataclass
class TurnClient:
    inner: ModelClient
    turns: Turns

    def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 512,
        temperature: float = 0.0,
        schema: dict[str, Any] | None = None,
    ) -> Completion:
        with self.turns.turn(model):
            return self.inner.chat(
                model, messages, max_tokens=max_tokens, temperature=temperature, schema=schema
            )
