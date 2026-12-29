"""Claude budget governor: keeps the system inside a Claude Pro plan.

Pro limits aren't published as exact numbers, so we budget in *calls* against a weekly
target the user sets, measured over rolling windows:

* Normal calls (planning, manager escalations) get an even daily share of the
  non-reserved part of the week.
* Critical calls (system-tier fixes) may also use the reserve, but never exceed the week.
* A rate-limit response from Claude starts a cooldown; nothing calls Claude until it ends.

When the governor says no, callers fall back to a local model or queue the work.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

from colony.store import Store

DAY_S = 86_400.0
WEEK_S = 7 * DAY_S
_COOLDOWN_KEY = "claude_cooldown_until"

Priority = Literal["normal", "critical"]


@dataclass(frozen=True)
class BudgetConfig:
    weekly_calls: int = 100
    reserve_fraction: float = 0.25  # held back for critical system-tier work

    def __post_init__(self) -> None:
        if self.weekly_calls < 1:
            raise ValueError("weekly_calls must be >= 1")
        if not 0.0 <= self.reserve_fraction < 1.0:
            raise ValueError("reserve_fraction must be in [0, 1)")


@dataclass(frozen=True)
class BudgetDecision:
    allowed: bool
    reason: str


class ClaudeBudget:
    def __init__(self, store: Store, config: BudgetConfig | None = None):
        self.store = store
        self.config = config or BudgetConfig()

    @property
    def daily_allowance(self) -> int:
        normal_week = self.config.weekly_calls * (1.0 - self.config.reserve_fraction)
        return max(1, math.floor(normal_week / 7))

    def used(self, window_s: float) -> int:
        return self.store.count_claude_calls(since=self.store.clock() - window_s)

    def cooldown_remaining(self) -> float:
        raw = self.store.kv_get(_COOLDOWN_KEY)
        return max(0.0, float(raw) - self.store.clock()) if raw else 0.0

    def check(self, priority: Priority = "normal") -> BudgetDecision:
        if (left := self.cooldown_remaining()) > 0:
            return BudgetDecision(False, f"rate-limit cooldown, {left:.0f}s left")
        week = self.used(WEEK_S)
        if week >= self.config.weekly_calls:
            return BudgetDecision(False, f"weekly budget spent ({week}/{self.config.weekly_calls})")
        if priority == "critical":
            return BudgetDecision(True, "ok (critical)")
        day = self.used(DAY_S)
        if day >= self.daily_allowance:
            return BudgetDecision(False, f"daily share spent ({day}/{self.daily_allowance})")
        return BudgetDecision(True, "ok")

    def record(self, purpose: str, ok: bool = True) -> None:
        self.store.record_claude_call(purpose, ok)

    def note_rate_limit(self, retry_after_s: float) -> None:
        until = self.store.clock() + max(60.0, retry_after_s)
        self.store.kv_set(_COOLDOWN_KEY, repr(until))

    def snapshot(self) -> dict[str, Any]:
        return {
            "weekly_calls": self.config.weekly_calls,
            "daily_allowance": self.daily_allowance,
            "used_24h": self.used(DAY_S),
            "used_7d": self.used(WEEK_S),
            "cooldown_s": round(self.cooldown_remaining()),
        }
