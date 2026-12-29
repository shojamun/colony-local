"""The gate every piece of art passes before a person or a model looks at it: all code.

A draft goes on to the squad lead only if it fits the art contract alongside the art in use,
is no worse by quality's measures, and changes something. `art_forms.rules` tells the worker
these rules beforehand, with the same numbers.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from colony.floor import art
from colony.quality import art_regressions

_MERGED = {"colors", "floors", "props", "interactions", "tint"}  # dicts that merge, not replace


def merge_slot(current: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    out = dict(current)
    for k, v in new.items():
        if k in _MERGED and isinstance(v, dict) and isinstance(current.get(k), dict):
            out[k] = {**current[k], **v}
        else:
            out[k] = v
    return out


def _short_error(exc: Exception) -> str:
    """The contract's own words, without the data they are about."""
    if isinstance(exc, ValidationError):
        found = [
            ".".join(map(str, e["loc"])) + ": " + e["msg"].removeprefix("Value error, ")
            for e in exc.errors()[:4]
        ]
        return "; ".join(found)[:600]
    return str(exc)[:600]


def check(slot: str, data: dict[str, Any], current: art.Art) -> tuple[art.Art | None, str]:
    """(the art with this slot changed, "") if `data` may be shown to a lead, else why not."""
    full = merge_slot(getattr(current, slot).model_dump(), data)
    try:
        candidate = art.Art.model_validate({**current.model_dump(), slot: full})
    except ValueError as exc:
        return None, "it breaks the art contract: " + _short_error(exc)
    if worse := art_regressions(current, candidate):
        return None, "it is worse than the art in use: " + "; ".join(worse)
    if candidate == current:
        return None, "it changes nothing"
    return candidate, ""
