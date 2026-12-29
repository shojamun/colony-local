"""The front desk: any request to the right teams, and a plain word on what wasn't done."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from colony.api import create_app
from colony.budget import ClaudeBudget
from colony.crew import Crew, Handed
from colony.frontdesk import OURS, Answer, FrontDesk, Team, ask, folder_for, recent
from colony.logs import EventLog, read_events
from colony.models import ChatMessage, Completion
from colony.store import Store
from colony.studio.desk import Desk


class Staff:
    """Plans as told, then checks as told."""

    def __init__(self, steps: list[tuple[str, str]], cannot: str = "", missing: str = "") -> None:
        self.steps, self.cannot, self.missing = steps, cannot, missing
        self.asked: list[str] = []

    def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
        said = messages[0]["content"]
        self.asked.append(said)
        reply: dict[str, object] = {"met": not self.missing, "missing": self.missing}
        if "List the parts of the request" in said:
            parts = [{"part": a, "team": t, "ask": "a team's description"} for t, a in self.steps]
            nobody = {"part": self.cannot, "team": "nobody", "ask": ""}
            reply = {"parts": [*parts, nobody] if self.cannot else parts}
        return Completion(json.dumps(reply), model, 1, 1, 1)


def front(tmp_path: Path, store: Store, log: EventLog, staff: Staff) -> tuple[FrontDesk, list[str]]:
    heard: list[str] = []

    def look_up(want: str, _: Path) -> Handed:
        heard.append(want)
        return Handed(True, "Towers are 330 m tall.")

    def draw(want: str, folder: Path) -> Handed:
        heard.append(want)
        folder.mkdir(parents=True)
        (folder / "a.png").write_bytes(b"png")
        return Handed(True, "A tower.", (folder / "a.png",))

    def fail(want: str, _: Path) -> Handed:
        return Handed(False, "No version passed.")

    teams = {
        "research": Team("reads", look_up),
        "art": Team("draws", draw),
        "code": Team("programs", fail),
    }
    return FrontDesk(store, Desk(staff, log, ""), teams, tmp_path / "requests"), heard


def answered(store: Store, desk: FrontDesk, log: EventLog, request: str = "a tower") -> Answer:
    task_id = ask(store, log, request)
    assert desk.run_once() == task_id
    rec = store.get(task_id)
    assert rec and rec.result
    return Answer(**json.loads(rec.result.output))


def test_teams_work_in_order_and_see_what_came_before(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    desk, heard = front(tmp_path, store, log, Staff([("research", "how tall"), ("art", "draw it")]))
    got = answered(store, desk, log)
    assert got.status == "done"
    assert heard[0].endswith("how tall") and "a tower" in heard[0]
    assert "only this part of it:\ndraw it\n" in heard[1] and "330 m" in heard[1]
    assert got.steps[1]["files"] == ["2/a.png"]
    assert desk.run_once() is None


@pytest.mark.parametrize(
    ("staff", "status", "says"),
    [
        (Staff([], "nobody here can cook"), "not done", "cook"),
        (Staff([]), "not done", "No team"),
        (Staff([("art", "a"), ("code", "b")]), "partly", ""),
        (Staff([("art", "a")], "no music here"), "partly", "music"),
        (Staff([("art", "a")], missing="it is not red"), "partly", "not red"),
        (Staff([("code", "b")]), "not done", ""),
    ],
)
def test_what_was_not_done_is_said(
    tmp_path: Path, store: Store, log: EventLog, staff: Staff, status: str, says: str
) -> None:
    desk, _ = front(tmp_path, store, log, staff)
    got = answered(store, desk, log)
    assert got.status == status
    assert says in got.missing
    assert got.text().lower().startswith(status)


def test_a_wish_for_colony_is_not_turned_down_and_the_rest_still_is(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    """23 of 40 were. The first cure lost what came with them: a mouse to buy, without a word."""

    class Second(Staff):
        def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
            said = messages[0]["content"]
            if "forget the rest" in said:
                part = said.split("forget the rest:\n")[1].split("\n")[0]
                return Completion(
                    json.dumps({"about": "", "colony": "globe" in part}), "m", 1, 1, 1
                )
            if "List the parts of the request" not in said:
                return super().chat(model, messages, **kw)
            parts = ["touch the globe", "the globe spins", "buy a mouse"]
            reply = {"parts": [{"part": p, "team": "nobody", "ask": ""} for p in parts]}
            return Completion(json.dumps(reply), model, 1, 1, 1)

    desk, heard = front(tmp_path, store, log, Second([]))
    assert desk.plan("globe and mouse")[:2] == ([], "touch the globe; the globe spins; buy a mouse")
    desk.teams = {**desk.teams, OURS: Team("changes Colony", desk.teams["research"].work)}
    got = answered(store, desk, log)
    assert (got.status, len(heard)) == ("partly", 1)  # one wish, so one plan
    assert "touch the globe\nthe globe spins" in heard[0]
    assert "buy a mouse" in got.missing and "globe" not in got.missing


def test_a_team_on_its_own_hears_the_request_as_it_was_made(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    desk, heard = front(tmp_path, store, log, Staff([("research", "look it up")]))
    answered(store, desk, log, "a 24x24 tower")
    assert heard == ["a 24x24 tower"]


def test_a_team_that_crashes_is_tried_again_and_then_reported(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    desk, _ = front(tmp_path, store, log, Staff([("research", "x")]))

    def crash(want: str, folder: Path) -> Handed:
        raise OSError("no model")

    desk.teams = {"research": Team("reads", crash)}
    ask(store, log, "anything")
    assert desk.run_once() and desk.run_once()
    assert desk.run_once() is None
    assert recent(store)[0]["state"] == "dead" and "no model" in str(recent(store)[0]["error"])


def test_requests_through_the_dashboard(tmp_path: Path, store: Store, log: EventLog) -> None:
    api = TestClient(create_app(store, ClaudeBudget(store), log, reports_dir=tmp_path / "reports"))
    assert api.post("/requests", json={"request": " "}).status_code == 422
    task_id = api.post("/requests", json={"request": "a tower"}).json()["id"]
    assert api.get("/requests").json()[0]["state"] == "queued"
    desk, _ = front(tmp_path, store, log, Staff([("art", "a")]))
    desk.run_once()
    shown = api.get("/requests").json()[0]
    assert (shown["id"], shown["answer"]["status"]) == (task_id, "done")
    for i in range(21):  # the frames on the floor went empty after this
        ask(store, log, f"anything {i}")
    assert task_id not in [r["id"] for r in api.get("/requests").json()]
    assert [r["id"] for r in api.get("/requests?drawings=true").json()] == [task_id]
    file = api.get(f"/requests/{task_id}/1/a.png")
    assert file.content == b"png" and file.headers["content-type"] == "image/png"
    (tmp_path / "secret.txt").write_text("s")
    for name in ("../../secret.txt", "..%2F..%2Fsecret.txt", "1/b.png"):
        assert api.get(f"/requests/{task_id}/{name}").status_code == 404


def test_a_requests_folder_leaves_room_for_file_names_on_windows() -> None:
    home = Path("C:/" + "x" * 178)  # as deep as the folder this was found in
    longest = (
        folder_for(home / "var" / "requests", "f" * 32) / "9" / "12-3" / ("n" * 24 + "-1-large.png")
    )
    assert len(str(longest)) < 260


def test_a_second_attempt_goes_on_where_the_first_stopped(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    staff = Staff([("research", "how tall"), ("art", "draw it")])
    desk, heard = front(tmp_path, store, log, staff)
    draw, seen = desk.teams["art"], list[object]()

    def crash_once(want: str, folder: Path) -> Handed:
        if not seen:
            seen.append(recent(store)[0]["progress"])
            raise OSError("the model server went away")
        return draw.work(want, folder)

    desk.teams = {**desk.teams, "art": Team("draws", crash_once)}
    task_id = ask(store, log, "a tower")
    assert desk.run_once() and desk.run_once()
    rec = store.get(task_id)
    assert rec and rec.result and Answer(**json.loads(rec.result.output)).status == "done"
    assert sum(h.endswith("how tall") for h in heard) == 1  # not looked up twice
    assert "330 m" in heard[-1]
    states = [s["state"] for s in seen[0]]  # type: ignore[attr-defined]
    assert states == ["done", ""]  # what the dashboard showed meanwhile
    assert store.kv_prefix("request:") == {}  # and nothing is left lying around


def test_a_follow_up_brings_along_what_it_follows(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    desk, heard = front(tmp_path, store, log, Staff([("art", "x")]))
    first = ask(store, log, "a grey tower")
    desk.run_once()
    second = ask(store, log, "make it blue", after=first)
    desk.run_once()
    assert "a grey tower" in heard[-1] and heard[-1].endswith("make it blue")
    ask(store, log, "now green", after=second)
    desk.run_once()
    at = [heard[-1].index(s) for s in ("a grey tower", "make it blue", "now green")]
    assert at == sorted(at)
    with pytest.raises(ValueError, match="no request to follow"):
        ask(store, log, "now green", after="nothing")


def test_parts_for_one_team_that_can_grow_become_one_step_with_helpers(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    """Eight icons used to be cut to four, one for each part a plan had room for."""

    class Helped(Staff):
        def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
            said = messages[0]["content"]
            if "Plan who makes what" in said:
                pieces = [{"title": f"icon {n}", "task": "draw"} for n in range(8)]
                plan = {"gets": "", "number": 8, "apart": True, "pieces": pieces, "shared": ""}
                return Completion(json.dumps(plan), model, 1, 1, 1)
            if "Look at them as one set" in said:
                return Completion('{"sees": "", "fine": true, "again": []}', model, 1, 1, 1)
            return super().chat(model, messages, **kw)

    staff = Helped([("art", f"icon {n}") for n in range(8)] + [("research", "how tall")])
    desk, heard = front(tmp_path, store, log, staff)
    desk.teams = {**desk.teams, "art": Team("draws", desk.teams["art"].work, Crew("artist", "one"))}
    got = answered(store, desk, log)
    assert got.status == "done"
    assert [s["team"] for s in got.steps] == ["art", "research"]
    assert len(got.steps[0]["files"]) == len(set(got.steps[0]["files"])) == 8
    assert got.steps[0]["files"][0] == "1/1-1/a.png"
    assert "how tall" in heard[-1]
    # what each helper did can be traced to the request, and nothing after it is
    log.emit("later")
    *during, later = read_events(log.path)[0]
    first = during[0]["task_id"]
    helpers = [e for e in during if e["event"].startswith("crew.")]
    assert len(helpers) >= 17 and all(e["request_id"] == first for e in helpers)
    assert "request_id" not in later


def test_a_long_result_comes_whole_as_a_file(tmp_path: Path, store: Store, log: EventLog) -> None:
    desk, _ = front(tmp_path, store, log, Staff([("research", "x")]))
    desk.teams = {"research": Team("reads", lambda want, folder: Handed(True, "word " * 2000))}
    got = answered(store, desk, log)
    assert got.steps[0]["files"] == ["1/all.txt"]
    assert (next((tmp_path / "requests").iterdir()) / "1/all.txt").read_text() == "word " * 2000


def test_a_part_the_plan_repeats_is_passed_on_once(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    staff = Staff([("art", "four icons")] * 4 + [("research", "how tall")])
    desk, _ = front(tmp_path, store, log, staff)
    desk.teams = {**desk.teams, "art": Team("draws", desk.teams["art"].work, Crew("artist", "one"))}
    assert desk.plan("x")[0] == [("art", "four icons"), ("research", "how tall")]
