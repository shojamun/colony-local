"""Management's memory: each slot's attempts outlive the plan, and feed the next one."""

from __future__ import annotations

from colony import memory
from colony.store import Store


def test_entries_are_kept_newest_first_and_capped(store: Store) -> None:
    for i in range(memory.KEEP + 5):
        memory.remember(store, "tiles", plan="p", round=i, outcome="kept", by="quality")
    got = memory.recall(store, "tiles")
    assert len(got) == memory.KEEP and got[0]["round"] == memory.KEEP + 4
    assert memory.recall(store, "palette") == []


def test_the_prompt_is_short_and_says_what_happened(store: Store) -> None:
    memory.remember(
        store,
        "tiles",
        plan="p1",
        round=1,
        outcome="kept",
        by="quality",
        reason="regression: floor lost texture " * 20,  # long reasons are clipped
        spec="A flat grey floor",
    )
    memory.remember(
        store, "tiles", plan="p2", round=1, outcome="adopted", by="best_practice", score=9
    )
    first, second = memory.lines(memory.recall(store, "tiles"))
    assert "adopted, score 9" in first and "kept (quality: regression" in second
    assert "Asked for: A flat grey floor" in second
    assert len(first + second) < 700
    assert memory.scores(memory.recall(store, "tiles")) == (
        "Your past scores for this slot, newest first: 9 (adopted)"
    )


def test_a_new_plan_starts_from_the_last_notes(store: Store) -> None:
    assert memory.last_notes(store, "decor") == []
    memory.remember(
        store, "decor", plan="p", round=2, outcome="kept", by="x", notes=["fewer crates"]
    )
    assert memory.last_notes(store, "decor") == ["fewer crates"]


def test_a_broken_entry_does_not_break_recall(store: Store) -> None:
    store.kv_set("memory:idle", "not json")
    assert memory.recall(store, "idle") == []


def test_repeats_are_one_line_so_older_lessons_stay_in_view(store: Store) -> None:
    """Four identical failures filled the manager's whole view of a slot, and what had once
    been adopted was gone from it."""

    def add(outcome: str, reason: str = "", spec: str = "") -> None:
        memory.remember(
            store, "decor", plan="p", round=1, outcome=outcome, by="m", reason=reason, spec=spec
        )

    add("adopted", spec="lamps by the doors")
    for i in range(6):
        add("kept the art in use", f"the reviewer preferred it ({i} vs 9)")
    add("no job", "the data breaks the art contract: Value error, desk at (10, 6) blocks a door")
    add("no job", "the data breaks the art contract: Value error, desk at (3, 2) blocks a door")
    add("no job", "the reference is worse: too grey")
    lines = memory.lines(memory.recall(store, "decor"))
    assert len(lines) == 4
    assert "too grey" in lines[0]
    assert "(3, 2)" in lines[1] and "2 times" in lines[1]  # the newest of them, counted
    assert "6 times" in lines[2]
    assert "lamps by the doors" in lines[3]


def test_the_last_adoption_is_shown_however_long_ago(store: Store) -> None:
    memory.remember(store, "idle", plan="p", round=1, outcome="adopted", by="m", spec="slow sway")
    for word in ("grey", "dark", "loud", "slow", "flat"):
        memory.remember(store, "idle", plan="p", round=1, outcome="kept", by="m", reason=word)
    lines = memory.lines(memory.recall(store, "idle"))
    assert len(lines) == memory.SHOW and "slow sway" in lines[-1]
