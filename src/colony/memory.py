"""Management's memory: what was tried on each art slot, and how it went.

Every time a plan finishes with a slot (adopted, kept, or no job got past the gate) the
Director writes one entry: the spec's gist, the outcome, who decided, why, the score, and
the notes from the reviewer, quality and the squad lead. Entries outlive plans, so the
next plan builds on them: the manager sees its recent attempts when it proposes, the
reviewer sees its past scores when it judges, and a fresh plan starts from the last notes.

Repeats are told once, with a count: a slot that failed the same way four times showed the
manager nothing else, not even what had been adopted.

Kept in the store (a short list per slot), so it survives restarts and costs nothing to
read. The dashboard's History tab shows it.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from colony.failures import classify
from colony.store import Store

KEEP = 30  # entries per slot
SHOW = 4  # entries shown in a prompt: the context is 8192 tokens
_CLIP = 160


def _key(slot: str) -> str:
    return f"memory:{slot}"


def _clip(text: str, n: int = _CLIP) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def remember(
    store: Store,
    slot: str,
    *,
    plan: str,
    round: int,
    outcome: str,
    by: str,
    reason: str = "",
    spec: str = "",
    score: Any = None,
    notes: list[str] | None = None,
) -> dict[str, Any]:
    entry = {
        "ts": store.clock(),
        "plan": plan,
        "round": round,
        "outcome": outcome,
        "by": by,
        "reason": _clip(reason),
        "spec": _clip(spec),
        "score": score,
        "notes": [_clip(n) for n in (notes or [])][:4],
    }
    entries = [entry, *recall(store, slot)][:KEEP]
    store.kv_set(_key(slot), json.dumps(entries))
    return entry


def recall(store: Store, slot: str) -> list[dict[str, Any]]:
    """Newest first."""
    raw = store.kv_get(_key(slot))
    try:
        entries = json.loads(raw) if raw else []
    except ValueError:
        return []
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def last_notes(store: Store, slot: str) -> list[str]:
    """The notes the last plan left for this slot, to start a new plan from."""
    entries = recall(store, slot)
    return list(entries[0].get("notes", [])) if entries else []


def _line(e: dict[str, Any]) -> str:
    when = time.strftime("%Y-%m-%d", time.localtime(float(e.get("ts", 0))))
    score = f", score {e['score']:g}" if isinstance(e.get("score"), int | float) else ""
    why = f" ({e['by']}: {e['reason']})" if e.get("reason") else ""
    spec = f" Asked for: {e['spec']}" if e.get("spec") else ""
    times = f", {e['times']} times" if e.get("times", 1) > 1 else ""
    return f"{when} r{e.get('round')}: {e.get('outcome')}{score}{times}{why}.{spec}"


def _adopted(e: dict[str, Any]) -> bool:
    return str(e.get("outcome", "")).startswith("adopted")


def condense(entries: list[dict[str, Any]], n: int = SHOW) -> list[dict[str, Any]]:
    """The `n` latest different things that happened, each as its newest entry with a count.
    The last adoption is always among them: it is what the next attempt builds on."""
    groups: dict[object, dict[str, Any]] = {}
    for i, e in enumerate(entries):
        reason = str(e.get("reason", ""))
        sig, _ = classify(reason)
        same = re.sub(r"\d+", "#", reason) if sig == "other" else sig
        key: object = i if _adopted(e) else (e.get("outcome"), e.get("by"), same)
        group = groups.setdefault(key, {**e, "times": 0})
        group["times"] += 1
    out = list(groups.values())
    last = next((g for g in out[n:] if _adopted(g)), None)
    return [*out[: n - 1], last] if last and not any(map(_adopted, out[:n])) else out[:n]


def lines(entries: list[dict[str, Any]], n: int = SHOW) -> list[str]:
    return [_line(e) for e in condense(entries, n)]


def headline(entries: list[dict[str, Any]]) -> str:
    """How a slot has gone lately, in a line: all the manager needs to decide what is next."""
    if not entries:
        return ""
    last = entries[0].get("notes") or []
    note = f" Last note: {_clip(last[-1])}" if last else ""
    return " ".join(lines(entries, 2)) + note


def scores(entries: list[dict[str, Any]], n: int = 6) -> str:
    """The reviewer's past verdicts, so its scale stays the same from plan to plan."""
    past = [f"{e['score']} ({e['outcome']})" for e in entries[:n] if e.get("score") is not None]
    return "Your past scores for this slot, newest first: " + ", ".join(past) if past else ""


# --- the History tab -------------------------------------------------------------------------


def history(store: Store, slots: list[str], reports_dir: Path) -> dict[str, Any]:
    """Every plan, newest first, with what happened to each slot; plus each slot's memory.

    Plans since memory began come from it. Older ones come from their reports, which say
    only which rounds each slot was adopted in."""
    from colony import reporter  # the reporter imports the store's world; keep it local

    by_slot = {s: recall(store, s) for s in slots}
    plans: dict[str, dict[str, Any]] = {}
    for slot, entries in by_slot.items():
        for e in reversed(entries):  # oldest first: rounds in order
            p = plans.setdefault(
                str(e["plan"]), {"plan": e["plan"], "start": e["ts"], "report": None, "slots": {}}
            )
            p["start"] = min(p["start"], e["ts"])
            p["slots"].setdefault(slot, []).append(
                {k: e.get(k) for k in ("round", "outcome", "score", "by", "reason")}
            )
    for meta in reporter.list_reports(reports_dir):
        title = str(meta.get("title") or "")
        if not title.startswith("Art direction ("):
            continue
        stamp = title[len("Art direction (") : -1]
        if stamp in plans:
            plans[stamp]["report"] = meta["id"]
            continue
        r = reporter.load(reports_dir, str(meta["id"])) or {}
        adopted = (r.get("art_direction") or {}).get("adopted") or {}
        plans[stamp] = {
            "plan": stamp,
            "start": float(r.get("since") or meta.get("created") or 0),
            "report": meta["id"],
            "slots": {  # a report names only the rounds a slot was adopted in
                s: [{"round": r, "outcome": "adopted"} for r in rounds] or [{"outcome": "kept"}]
                for s, rounds in adopted.items()
            },
        }
    return {
        "plans": sorted(plans.values(), key=lambda p: -float(p["start"])),
        "slots": {
            s: {
                "tries": len(es),
                "adoptions": sum(map(_adopted, es)),
                "entries": es,
            }
            for s, es in by_slot.items()
        },
    }
