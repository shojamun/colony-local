"""Everyone has a name of their own, and the floor and the feed go by it."""

from __future__ import annotations

from collections import Counter

from colony.dashboard import scene as dash
from colony.floor.layout import STAFF
from colony.people import NAMES, called
from colony.schemas import Role


def test_everyone_has_a_name_of_their_own() -> None:
    assert set(NAMES) == set(Role)
    names = Counter(n for some in NAMES.values() for n in some)
    assert max(names.values()) == 1
    assert called("manager") == "Ember" and called("executor-2") == "Cedar"
    assert called("lead-1") == called("lead-7") != called("lead-2")  # more squads than names
    assert called("nobody") == called("") == ""


def test_the_floor_and_the_feed_go_by_name() -> None:
    now = 1000.0
    events = [
        {"event": "model.call", "ts": now - 9, "agent": "executor", "worker": "w1"},
        {"event": "model.call", "ts": now - 6, "agent": "manager"},
    ]
    s = dash.scene(events, now)
    on_floor = {a["name"]: a["called"] for a in s["agents"]}
    assert on_floor["executor-1"] == "Vesper" and set(STAFF) <= set(on_floor)
    assert s["feed"] == ["6s ago \u00b7 Ember is thinking", "9s ago \u00b7 Vesper is thinking"]
