"""Is a new way better than the old one, or was it luck? For the coach."""

from __future__ import annotations

import hashlib
from math import comb
from typing import Any

from colony.scorecard import Case

CHANCE = 0.035  # an idea is adopted if luck alone would do as well less often than this


def luck(wins: int, losses: int) -> float:
    """How often a coin would do at least this well (sign test, one-sided)."""
    n = wins + losses
    return float(sum(comb(n, k) for k in range(wins, n + 1)) / 2**n)


def shown(case: Case) -> bool:
    """Half of the cases may be looked at for ideas. The others only judge them."""
    return hashlib.sha256(case.key.encode()).digest()[0] % 2 == 0


def verdict(pairs: dict[str, dict[str, str]], seen: set[str]) -> tuple[bool, str]:
    """Is the new way better? `pairs`: case -> what came of it `now` and with the `new` advice."""

    def score(keys: set[str]) -> tuple[int, int]:
        both = [pairs[k] for k in keys]
        wins = sum(p["new"] == "pass" != p["now"] for p in both)
        return wins, sum(p["now"] == "pass" != p["new"] for p in both)

    wins, losses = score(set(pairs))
    fresh_wins, fresh_losses = score(set(pairs) - seen)
    wrong = {arm: sum(p[arm] == "misled" for p in pairs.values()) for arm in ("now", "new")}
    said = f"{wins} cases better, {losses} worse"
    if wins <= losses:
        return False, f"{said}: no gain"
    if luck(wins, losses) > CHANCE:
        return False, f"{said}: that can be luck"
    if fresh_wins <= fresh_losses:
        return False, f"{said}, but not on the cases it was never shown"
    if wrong["new"] > wrong["now"]:
        return False, f"{said}, but {wrong['new']} wrong results got through, not {wrong['now']}"
    return True, said


def both_ways(cases: dict[str, Case], nth: int) -> list[list[Any]]:
    """Every case with and without the idea, each first half of the time."""
    arms = ("now", "new"), ("new", "now")
    return [[k, a, nth] for n, k in enumerate(cases) for a in arms[(n + nth) % 2]]
