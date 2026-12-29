"""Lessons: short rules learned from repeated failures, handed to the agents that need them.

The resolver writes them and the executor reads them in its prompt. Each audience keeps at most
MAX_LESSONS, newest first, deduplicated by the failure signature they came from. When full, the
lesson needed least often goes: dropping the oldest once threw out "never import random", and
that mistake then tripled.
"""

from __future__ import annotations

import json
import time
from typing import Any, Literal

from colony.store import Store

Audience = Literal["executor"]
AUDIENCES: tuple[Audience, ...] = ("executor",)
MAX_LESSONS = 8
MAX_CHARS = 240


def _key(audience: Audience) -> str:
    return f"lessons:{audience}"


def all_lessons(store: Store, audience: Audience) -> list[dict[str, Any]]:
    raw = store.kv_get(_key(audience))
    try:
        items = json.loads(raw) if raw else []
    except ValueError:
        return []
    return [i for i in items if isinstance(i, dict) and isinstance(i.get("text"), str)]


def lessons(store: Store, audience: Audience) -> list[str]:
    return [i["text"] for i in all_lessons(store, audience)]


def add_lesson(store: Store, audience: Audience, signature: str, text: str) -> bool:
    """Add or refresh a lesson. Returns True if it is new for this audience."""
    text = " ".join(text.split())[:MAX_CHARS]
    items = all_lessons(store, audience)
    old = next((i for i in items if i.get("sig") == signature), None)
    # how often it was needed is remembered after it drops out, so a returning lesson stays
    counts = json.loads(store.kv_get(f"lessons:needed:{audience}") or "{}")
    counts[signature] = counts.get(signature, 0) + 1
    store.kv_set(f"lessons:needed:{audience}", json.dumps(counts))
    items = [i for i in items if i is not old]
    while len(items) >= MAX_LESSONS:
        # least needed first; among equals the oldest, which is last in the list
        items.remove(min(reversed(items), key=lambda i: counts.get(i.get("sig"), 0)))
    items.insert(0, {"sig": signature, "text": text, "ts": time.time()})
    store.kv_set(_key(audience), json.dumps(items))
    return old is None
