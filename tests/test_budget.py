from __future__ import annotations

import pytest

from colony.budget import DAY_S, BudgetConfig, ClaudeBudget
from colony.store import Store


def make(store: Store, weekly: int = 70, reserve: float = 0.0) -> ClaudeBudget:
    return ClaudeBudget(store, BudgetConfig(weekly_calls=weekly, reserve_fraction=reserve))


def test_daily_share(store: Store) -> None:
    b = make(store, weekly=100, reserve=0.3)
    assert b.daily_allowance == 10  # 70 normal calls over 7 days


def test_normal_calls_stop_at_daily_share(store: Store) -> None:
    b = make(store, weekly=70)  # 10/day
    for _ in range(10):
        assert b.check().allowed
        b.record("plan")
    d = b.check()
    assert not d.allowed and "daily" in d.reason


def test_critical_uses_reserve_but_not_past_week(store: Store, clock) -> None:
    b = make(store, weekly=14, reserve=0.5)  # 1/day normal, 7 held back
    b.record("plan")
    assert not b.check("normal").allowed
    assert b.check("critical").allowed
    for _ in range(13):
        b.record("fix")
    d = b.check("critical")
    assert not d.allowed and "weekly" in d.reason


def test_rolling_window_frees_budget(store: Store, clock) -> None:
    b = make(store, weekly=7)  # 1/day
    b.record("plan")
    assert not b.check().allowed
    clock.advance(DAY_S + 1)
    assert b.check().allowed


def test_rate_limit_cooldown_blocks_everything(store: Store, clock) -> None:
    b = make(store)
    b.note_rate_limit(120)
    assert not b.check("critical").allowed
    clock.advance(121)
    assert b.check("critical").allowed


def test_bad_config_rejected() -> None:
    with pytest.raises(ValueError):
        BudgetConfig(weekly_calls=0)
    with pytest.raises(ValueError):
        BudgetConfig(reserve_fraction=1.0)
