"""Helpers on demand: a large assignment gets as many as it needs, and one lead answers for them."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from colony.crew import AT_ONCE, MOST, Crew, Handed, progress, together
from colony.logs import EventLog, read_events
from colony.models import ChatMessage, Completion
from colony.studio.desk import Desk
from colony.studio.pixels import write_png
from colony.teams import side_by_side

Again = list[dict[str, object]]


class Lead:
    """Splits and reviews as told."""

    def __init__(self, titles: list[str], number: int = 0, apart: bool = True, shared: str = ""):
        pieces = [{"title": t, "task": f"make {t}"} for t in titles]
        self.plan = {"gets": "", "number": number or len(titles), "apart": apart}
        self.plan |= {"pieces": pieces, "shared": shared}
        self.again: Again = []
        self.fine = True
        self.asked: list[ChatMessage] = []

    def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
        self.asked.append(messages[0])
        split = "Plan who makes what" in messages[0]["content"]
        reply = self.plan if split else {"sees": "", "fine": self.fine, "again": self.again}
        return Completion(json.dumps(reply), model, 1, 1, 1)


def crew_of(
    lead: Lead, log: EventLog, tmp_path: Path, crew: Crew | None = None
) -> Callable[..., Handed]:
    def go(
        work: Callable[[str, Path], Handed],
        kept: dict[str, Any] | None = None,
        save: Callable[[], None] = lambda: None,
    ) -> Handed:
        how = crew or Crew("squad_lead", "one text")
        state = {} if kept is None else kept
        return together(Desk(lead, log, ""), "writing", how, work, "all", tmp_path, state, save)

    return go


def done(told: str, _: Path) -> Handed:
    return Handed(True, f"<{told}>")


def test_every_piece_gets_a_helper_who_knows_what_the_set_has_in_common(
    log: EventLog, tmp_path: Path
) -> None:
    got = crew_of(Lead(["a", "b", "c"], shared="in blue"), log, tmp_path)(done)
    assert got.ok
    for t in "abc":
        assert f"## {t}\n<{t}. make {t}\n\nAll pieces of the set: in blue>" in got.said
    assert got.said.index("## a") < got.said.index("## b") < got.said.index("## c")


@pytest.mark.parametrize("lead", [Lead(["a"]), Lead(["a", "b"], apart=False)])
def test_one_thing_or_pieces_that_need_each_other_stay_with_one(
    lead: Lead, log: EventLog, tmp_path: Path
) -> None:
    assert crew_of(lead, log, tmp_path)(done).said == "<all>"  # in the words it came in


def test_helpers_work_at_the_same_time_but_never_more_than_the_card_takes(
    log: EventLog, tmp_path: Path
) -> None:
    lock, now, most = threading.Lock(), 0, 0
    met = threading.Barrier(AT_ONCE, timeout=10)  # breaks unless that many are at work together

    def work(told: str, _: Path) -> Handed:
        nonlocal now, most
        with lock:
            now += 1
            most = max(most, now)
        met.wait()
        with lock:
            now -= 1
        return Handed(True, "")

    names = [str(n) for n in range(AT_ONCE * 3)]
    assert crew_of(Lead(names), log, tmp_path)(work).ok
    assert most == AT_ONCE


def test_what_one_helper_cannot_do_goes_to_another_with_the_reason(
    log: EventLog, tmp_path: Path
) -> None:
    heard = []

    def work(told: str, _: Path) -> Handed:
        heard.append(told)
        return Handed("make b" not in told or "sent back: too dark" in told, "too dark")

    got = crew_of(Lead(["a", "b"]), log, tmp_path)(work)
    assert got.ok and "Not done" not in got.said
    assert len(heard) == 3


def test_what_nobody_could_do_is_said(log: EventLog, tmp_path: Path) -> None:
    def work(told: str, _: Path) -> Handed:
        return Handed("make b" not in told, "no such bird")

    got = crew_of(Lead(["a", "b"]), log, tmp_path)(work)
    assert got.ok and "Not done:\n- b: no such bird" in got.said
    lead = Lead(["a", "b", "c"])  # and the lead doesn't look for it among the others
    crew_of(lead, log, tmp_path)(work)
    assert "make a" in lead.asked[-1]["content"] and "make b" not in lead.asked[-1]["content"]
    assert "This came in:\nall" not in lead.asked[-1]["content"]
    assert not crew_of(Lead(["a", "b"]), log, tmp_path)(lambda *_: Handed(False, "no")).ok


def test_more_than_a_crew_can_do_is_said(log: EventLog, tmp_path: Path) -> None:
    names = [str(n) for n in range(MOST)]
    assert "12 of the 20 asked for" in crew_of(Lead(names, 20), log, tmp_path)(done).said
    # 15 captions by 3 helpers are all there
    assert "asked for" not in crew_of(Lead(["a", "b", "c"], 15), log, tmp_path)(done).said


def test_the_lead_sees_the_set_and_has_the_odd_one_out_redone(
    log: EventLog, tmp_path: Path
) -> None:
    def work(told: str, folder: Path) -> Handed:
        folder.mkdir(parents=True)
        files = (folder / "x-large.png", folder / "x.png")
        for f in files:
            f.write_bytes(write_png([[(255, 0, 0, 255)] * 8] * 8))
        return Handed(True, "red" if "sent back: match" in told else "blue", files)

    lead = Lead(["a", "b"])
    lead.fine, lead.again = False, [{"number": 2, "change": "match the first"}]
    got = crew_of(lead, log, tmp_path, Crew("art_director", "one", side_by_side))(work)
    assert "## a\nblue" in got.said and "## b\nred" in got.said
    assert "images" in lead.asked[-1]
    assert [f.parent.name for f in got.files] == ["1-1", "1-1", "2-2", "2-2"]
    assert all(f.exists() for f in got.files)


@pytest.mark.parametrize("fine", [True, False])
def test_a_good_piece_is_never_lost_to_the_lead_s_review(
    fine: bool, log: EventLog, tmp_path: Path
) -> None:
    """Asked to list changes, a lead that was content wrote "none" for two pieces."""
    tries: list[str] = []

    def work(told: str, _: Path) -> Handed:
        tries.append(told)
        return Handed("sent back" not in told, "good" if "sent back" not in told else "bad")

    lead = Lead(["a", "b"])
    lead.fine, lead.again = fine, [{"number": 1, "change": "none"}]
    got = crew_of(lead, log, tmp_path)(work)
    assert got.said.count("good") == 2 and "bad" not in got.said
    assert len(tries) == (2 if fine else 3)


def test_after_a_crash_only_the_rest_is_done(log: EventLog, tmp_path: Path) -> None:
    kept: dict[str, Any] = {}
    saved: list[str] = []
    heard: list[str] = []
    up = False

    def work(told: str, _: Path) -> Handed:
        heard.append(told[0])
        if told[0] == "b" and not up:
            raise OSError("the model server went away")
        return Handed(True, "")

    go = crew_of(Lead(["a", "b", "c"]), log, tmp_path)
    with pytest.raises(OSError, match="went away"):
        go(work, kept, lambda: saved.append(json.dumps(kept)))
    up = True
    assert go(work, json.loads(saved[-1])).ok
    assert sorted(heard) == ["a", "b", "b", "c"]


def test_a_piece_that_always_crashes_does_not_take_the_others_down(
    log: EventLog, tmp_path: Path
) -> None:
    kept: dict[str, Any] = {}

    def work(told: str, _: Path) -> Handed:
        if told[0] == "b":
            raise ValueError("odd")
        return Handed(True, "fine")

    go = crew_of(Lead(["a", "b"]), log, tmp_path)
    with pytest.raises(ValueError, match="odd"):
        go(work, kept)
    got = go(work, kept)
    assert got.ok and "## a\nfine" in got.said and "- b: It crashed" in got.said


def test_the_dashboard_hears_how_far_a_crew_is(log: EventLog, tmp_path: Path) -> None:
    kept: dict[str, Any] = {}
    seen: list[str] = []
    crew_of(Lead(["a", "b", "c"]), log, tmp_path)(done, kept, lambda: seen.append(progress(kept)))
    assert seen[0] == "0 of 3 pieces, 2 helpers on it"
    assert "2 of 3 pieces, 1 helper on it" in seen
    assert progress({}) == ""
    names = [e["event"] for e in read_events(log.path)[0]]
    assert names.count("crew.started") == names.count("crew.finished") == 3


def test_the_lead_knows_when_it_sees_only_the_start_of_a_text(
    log: EventLog, tmp_path: Path
) -> None:
    lead = Lead(["a", "b"])
    crew_of(lead, log, tmp_path)(
        lambda told, _: Handed(True, "x" * (3000 if "make b" in told else 9))
    )
    assert lead.asked[-1]["content"].count("not shown") == 1
