from __future__ import annotations

import os
from pathlib import Path

import pytest

from colony.logs import EventLog
from colony.store import Store


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def store(clock: FakeClock) -> Store:
    s = Store(":memory:", clock=clock)
    yield s  # type: ignore[misc]
    s.close()


@pytest.fixture
def log(tmp_path: Path, clock: FakeClock) -> EventLog:
    return EventLog(tmp_path / "events.jsonl", clock=clock)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get("COLONY_LIVE") == "1":
        return
    skip = pytest.mark.skip(reason="live model test; set COLONY_LIVE=1")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)
