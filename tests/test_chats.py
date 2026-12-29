"""Conversations: what is kept, what comes along, what is shown while it happens, and stopping."""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from colony import chats, live
from colony.api import create_app
from colony.budget import ClaudeBudget
from colony.crew import Handed
from colony.dashboard import scene as dash
from colony.frontdesk import LEASE_S, SELF, Answer, FrontDesk, Team, ask, folder_for, serve, stop
from colony.improve import busy
from colony.live import Live, Stopped, text_so_far
from colony.logs import EventLog
from colony.models import ChatMessage, Completion, OllamaClient
from colony.progress import EXPECT_S, expect, let_people_first
from colony.schemas import Role
from colony.store import Store
from colony.studio.desk import Desk


class Staff:
    """Gives everything to one team, and is content."""

    def __init__(self, team: str = "writing") -> None:
        self.team, self.asked, self.refers = team, list[str](), True

    def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
        said = messages[0]["content"]
        self.asked.append(said)
        reply: dict[str, object] = {"met": True, "missing": ""}
        if "List the parts of the request" in said:
            reply = {"refers": self.refers, "parts": [{"part": "it", "team": self.team, "ask": ""}]}
        elif "Sum it up" in said:
            reply = {"summary": f"SUMMARY {sum('Sum it up' in a for a in self.asked)}"}
        return Completion(json.dumps(reply), model, 1, 1, 1)


Work = Callable[[str, Path], Handed]


def office(
    tmp_path: Path, store: Store, log: EventLog, work: Work | None = None, team: str = "writing"
) -> tuple[FrontDesk, list[str], Staff]:
    heard: list[str] = []

    def write(want: str, folder: Path) -> Handed:
        heard.append(want)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "a.txt").write_text("a", "utf-8")
        return Handed(True, f"answer {len(heard)}", (folder / "a.txt",))

    staff = Staff(team)
    own = log.bind()
    desk = FrontDesk(
        store, Desk(staff, own, ""), {team: Team("does", work or write)}, tmp_path / "requests"
    )
    own.heard = desk.live.event
    return desk, heard, staff


def chat_of(store: Store, task_id: str) -> str:
    rec = store.get(task_id)
    assert rec and rec.chat_id
    return rec.chat_id


def answer(store: Store, task_id: str) -> Answer:
    rec = store.get(task_id)
    assert rec and rec.result
    return Answer(**json.loads(rec.result.output))


# --- what comes along ---------------------------------------------------------------------------


def test_a_message_knows_its_own_chat_and_no_other(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    desk, heard, _ = office(tmp_path, store, log)
    first = ask(store, log, "a grey tower")
    ask(store, log, "a secret recipe")
    # sent before the first is answered: it waits, and then knows the answer
    ask(store, log, "make it blue", chat=chat_of(store, first))
    for _ in range(3):
        desk.run_once()
    assert heard[0] == "a grey tower"
    assert "a grey tower" in heard[2] and "answer 1" in heard[2]
    assert heard[2].endswith("make it blue") and "secret" not in heard[2]


def test_a_long_chat_is_summed_up_now_and_then(tmp_path: Path, store: Store, log: EventLog) -> None:
    desk, heard, staff = office(tmp_path, store, log)
    chat = chat_of(store, ask(store, log, "message number 1"))
    for n in range(2, 14):
        desk.run_once()
        desk._tidy(chat)
        ask(store, log, f"message number {n}", chat=chat)
    desk.run_once()
    sums = sum("Sum it up" in a for a in staff.asked)
    assert sums == 3  # for 13 messages, not one each
    last = heard[-1]
    assert f"SUMMARY {sums}" in last and "message number 1\n" not in last
    assert "message number 11\n" in last and "message number 12\n" in last
    longest = max(len(h) for h in heard)
    room = sum(chats.SHOWN) + len(chats.SHOWN) * (chats.ASKED + 100) + 1500
    assert longest < room < 11_000  # about a third of the model's window


def test_doing_it_again_starts_from_where_it_was(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    desk, heard, _ = office(tmp_path, store, log)
    first = ask(store, log, "a joke")
    desk.run_once()
    chat = chat_of(store, first)
    ask(store, log, "a sadder one", chat=chat)
    desk.run_once()
    again = ask(store, log, "a joke", chat=chat, again=first)
    desk.run_once()
    assert heard[-1] == "a joke" and not answer(store, again).reused
    with pytest.raises(ValueError, match="isn't in this chat"):
        ask(store, log, "a joke", chat=chat, again=ask(store, log, "elsewhere"))


# --- answers used again -------------------------------------------------------------------------


def test_the_same_question_gets_the_same_answer_for_a_day(
    tmp_path: Path, store: Store, log: EventLog, clock: Any
) -> None:
    desk, heard, _ = office(tmp_path, store, log)
    first = ask(store, log, "why is the sky blue")
    desk.run_once()
    second = ask(store, log, "why is the sky blue")
    desk.run_once()
    got = answer(store, second)
    assert len(heard) == 1 and got.reused == first and got.steps[0]["said"] == "answer 1"
    assert (folder_for(desk.folder, second) / got.steps[0]["files"][0]).is_file()
    # after something else was said, the same words may mean something else
    ask(store, log, "why is the sky blue", chat=chat_of(store, first))
    desk.run_once()
    assert len(heard) == 2
    clock.advance(chats.REUSE_S + 1)
    ask(store, log, "why is the sky blue")
    desk.run_once()
    assert len(heard) == 3


# --- several at once, and stopping --------------------------------------------------------------


def test_two_chats_at_once_but_one_message_of_each(store: Store, log: EventLog) -> None:
    one = ask(store, log, "first")
    ask(store, log, "second", chat=chat_of(store, one))
    other = ask(store, log, "elsewhere")
    got = [store.claim(Role.FRONT_DESK, w) for w in ("a", "b", "c")]
    assert [t and t.id for t in got] == [one, other, None]


def test_stop_reaches_the_work_and_keeps_what_is_done(
    tmp_path: Path, store: Store, log: EventLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("colony.frontdesk.LOOK_S", 0.01)
    started = threading.Event()

    def work(want: str, _: Path) -> Handed:
        started.set()
        try:
            desk.live.nap(20)
        except Exception:  # agents forgive a failed try; a stop isn't one
            return Handed(True, "carried on")
        return Handed(True, "never stopped")

    desk, _, _ = office(tmp_path, store, log, work)
    task = ask(store, log, "a long story")
    lane = threading.Thread(target=desk.run_once)
    lane.start()
    assert started.wait(5)
    assert stop(store, log, task)
    lane.join(5)
    assert not lane.is_alive()
    assert answer(store, task).status == "stopped"
    assert not stop(store, log, task) and not stop(store, log, "nothing")
    assert store.kv_prefix(chats.LIVE) == {}
    # one that nobody began, and the lane is fine
    waiting = ask(store, log, "never begun")
    assert stop(store, log, waiting) and desk.run_once() is None


def test_a_lane_that_crashes_takes_the_desk_down(
    tmp_path: Path, store: Store, log: EventLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    good, bad = (office(tmp_path, store, log)[0] for _ in range(2))
    monkeypatch.setattr(bad, "run_once", lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        serve([good, bad], closing := threading.Event())
    assert closing.is_set()


def test_small_talk_is_not_checked_by_anyone(tmp_path: Path, store: Store, log: EventLog) -> None:
    desk, _, staff = office(tmp_path, store, log, lambda *_: Handed(True, "Hi!"), SELF)
    task = ask(store, log, "what can you do")
    desk.run_once()
    assert answer(store, task).status == "done" and len(staff.asked) == 1  # the plan
    for words, planned in (("Great, thank you!", 0), ("Hi there", 0), ("thanks, now draw it", 1)):
        staff.asked.clear()
        ask(store, log, words)
        desk.run_once()
        assert len(staff.asked) == planned, words


def test_a_message_that_stands_alone_goes_without_the_conversation(
    tmp_path: Path, store: Store, log: EventLog
) -> None:
    desk, heard, staff = office(tmp_path, store, log)
    chat = chat_of(store, ask(store, log, "three knots"))
    desk.run_once()
    staff.refers = False
    ask(store, log, "a slogan for crabs", chat=chat)
    desk.run_once()
    assert heard[-1] == "a slogan for crabs"
    assert "three knots" in staff.asked[-2] and "three knots" not in staff.asked[-1]  # plan, check


def test_the_model_is_loaded_when_someone_is_about_to_ask(
    tmp_path: Path, store: Store, log: EventLog, clock: Any
) -> None:
    desk, _, _ = office(tmp_path, store, log)
    loaded: list[int] = []
    desk.warm, desk._warmed = lambda: loaded.append(1), 0
    desk._get_ready()
    assert not loaded
    expect(store)
    desk._get_ready()
    desk._get_ready()
    assert len(loaded) == 1
    clock.advance(1)
    expect(store)
    ask(store, log, "work")  # then the request loads what it needs
    desk._get_ready()
    assert len(loaded) == 1


def test_colony_s_own_work_waits_for_people(store: Store, log: EventLog, clock: Any) -> None:
    naps: list[float] = []

    def nap(seconds: float) -> None:
        naps.append(seconds)
        clock.advance(seconds)

    assert busy(store, None) is None
    expect(store)
    assert busy(store, None) == "someone is at the chat"
    clock.advance(EXPECT_S)
    assert busy(store, None) is None
    ask(store, log, "a story")
    let_people_first(store, nap)
    assert not naps  # nobody works on it yet, maybe nobody is there
    store.claim(Role.FRONT_DESK, "desk")
    let_people_first(store, nap)  # goes on by itself when the desk is gone without a word
    assert LEASE_S <= sum(naps) <= LEASE_S + 5


# --- while it happens ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ('{"text": "Hel', "Hel"),
        ('{ "text":"a \\"b\\" \\n c\\', 'a "b" \n c'),
        ('{"text": "\\u00e9\\u00', "é"),
        ('{"text": "\\ud83d', ""),
        ('{"text": "done"}', "done"),
        ('{"work": "thinking', ""),
        ("", ""),
    ],
)
def test_text_is_readable_while_it_is_written(raw: str, text: str) -> None:
    assert text_so_far(raw) == text


def test_live_tells_steps_tokens_and_only_its_own_writing(log: EventLog) -> None:
    now = Live()
    log.heard = now.event
    now.start()
    log.emit("request.step", team="writing")
    log.bind(worker="w").emit("crew.started", helper=1, piece="a poem")
    log.emit("model.call", tokens_in=5, tokens_out=2)
    helper = threading.Thread(target=now.hear, args=('{"text": "helper',))
    helper.start()
    helper.join()
    got = now.news()
    assert got and [s["text"] for s in got["steps"]] == [
        "Writing started",
        "Helper 1 started: a poem",
    ]
    assert got["tokens"] == 7 and got["text"] == ""
    assert now.news() is None
    now.hear('{"text": "mine')
    now.hear('{"met": tr')  # the check that follows doesn't wipe it
    assert (got := now.news()) is None or got["text"] == ""
    now.hear('{"text": "mine')
    assert (got := now.news()) and got["text"] == "mine"


def test_replies_stream_and_can_be_cut_short() -> None:
    lines = [{"message": {"content": c}, "done": False} for c in ("one ", "two")]
    lines.append({"message": {"content": ""}, "done": True, "eval_count": 2})
    body = "\n".join(json.dumps(x) for x in lines)
    sent: list[dict[str, Any]] = []

    def serve(r: httpx.Request) -> httpx.Response:
        sent.append(json.loads(r.content))
        return httpx.Response(200, text=body)

    now = Live()
    c = OllamaClient(transport=httpx.MockTransport(serve), live=now)
    msgs: list[ChatMessage] = [{"role": "user", "content": "hi"}]
    out = c.chat("m", msgs)
    assert sent[0]["stream"] and out.text == "one two" and out.tokens_out == 2
    now.stopped.set()
    with pytest.raises(Stopped):
        c.chat("m", msgs)
    now.start()
    for broken in (json.dumps(lines[0]), json.dumps({"error": "out of memory"})):
        bad = httpx.MockTransport(lambda _, b=broken: httpx.Response(200, text=b))  # type: ignore[misc]
        with pytest.raises(httpx.RemoteProtocolError):
            OllamaClient(transport=bad, live=now).chat("m", msgs)


def test_the_stream_sends_what_changed(tmp_path: Path, store: Store, log: EventLog) -> None:
    desk, _, _ = office(tmp_path, store, log)
    chat = chat_of(store, ask(store, log, "hello there"))

    async def look() -> list[dict[str, Any]]:
        looks = 0

        async def gone() -> bool:
            nonlocal looks
            looks += 1
            if looks == 3:
                await asyncio.to_thread(desk.run_once)
            return looks > 5

        news = chats.stream(store, chat, lambda _: [], gone)
        return [json.loads(n[6:]) async for n in news]

    got = asyncio.run(look())
    kinds = [next(iter(g)) for g in got]
    assert kinds == ["chats", "turn", "chats", "turn"]  # and nothing while nothing changed
    assert got[1]["turn"]["answer"] is None and got[3]["turn"]["answer"]["status"] == "done"


# --- kept ---------------------------------------------------------------------------------------


def test_requests_from_before_chats_become_chats(tmp_path: Path, log: EventLog) -> None:
    path = tmp_path / "old.db"
    store = Store(path)
    first = ask(store, log, "a tower")
    second = ask(store, log, "make it blue", after=first)
    lone = ask(store, log, "a poem")
    store.close()
    db = sqlite3.connect(path)
    db.executescript("DROP INDEX idx_tasks_chat; ALTER TABLE tasks DROP COLUMN chat_id;")
    db.execute("DELETE FROM chats")
    db.commit()
    db.close()
    store = Store(path)
    assert chats.bring_in(store) == 3 and chats.bring_in(store) == 0
    assert chat_of(store, first) == chat_of(store, second) != chat_of(store, lone)
    assert {c["title"]: c["messages"] for c in store.chats()} == {"a tower": 2, "a poem": 1}
    store.close()


def test_chats_through_the_dashboard(tmp_path: Path, store: Store, log: EventLog) -> None:
    desk, _, _ = office(tmp_path, store, log)
    app = create_app(store, ClaudeBudget(store), log)
    with TestClient(app) as c:
        made = c.post("/chats", json={"request": "100% wool socks"}).json()
        other = c.post("/chats", json={"request": "100 owls"}).json()
        desk.run_once()
        url = f"/chats/{made['chat']}"
        c.post(f"{url}/messages", json={"request": "and gloves"})

        def titles(q: str = "", archived: bool = False) -> list[str]:
            found = c.get("/chats", params={"q": q, "archived": archived}).json()
            return [x["title"] for x in found]

        assert titles("100%") == ["100% wool socks"] and titles("GLOVES") == ["100% wool socks"]
        assert titles("answer 1") == ["100% wool socks"] and titles("nowhere") == []
        assert c.patch(url, json={"title": "Socks", "pinned": True}).json()["title"] == "Socks"
        assert titles()[0] == "Socks"
        c.patch(url, json={"archived": True})
        assert titles() == ["100 owls"] and titles(archived=True) == ["Socks"]
        text = c.get(f"{url}/export").text
        assert "# Socks" in text and "answer 1" in text and "and gloves" in text
        assert c.post(f"/requests/{other['id']}/stop").json() == {"stopped": True}
        assert c.post("/chats/ready").status_code == 204
        assert c.post("/chats", json={"request": "x"}).status_code == 422
        assert c.patch(url, json={"title": ""}).status_code == 422
        for lost in (c.patch("/chats/none", json={}), c.get("/chats/none/export")):
            assert lost.status_code == 404
        assert c.post("/chats/none/messages", json={"request": "hello"}).status_code == 404


def test_an_answer_with_many_long_parts_can_be_kept() -> None:
    steps = [{"team": "writing", "ask": "", "ok": True, "said": "x" * 4000, "files": []}] * 12
    went = [{"ts": 1.0, "text": "y" * 160}] * live.STEPS
    from colony.frontdesk import _result

    assert _result("t", Answer("r", "done", "", steps, went)).ok


PAGE_TEST = """
const el = (tag, props, ...kids) => ({ tag, ...props, kids, append(...k) { this.kids.push(...k); }, tagName: tag.toUpperCase() });
%s
const flat = n => typeof n === "string" ? n : `<${n.tag}${n.href ? " " + n.href : ""}>${n.textContent || ""}${n.kids.map(flat).join("")}</${n.tag}>`;
console.log(JSON.stringify(JSON.parse(process.argv[1]).map(t => markdown(t).map(flat).join(""))));
"""  # noqa: E501


def test_answers_are_shown_as_text_and_never_run() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    js = (Path(dash.__file__).parent / "static" / "chat.js").read_text("utf-8")
    part = js[js.index("function inline(") : js.index("// --- one message and its answer")]
    said = {
        "## Hi\n**b** and *i* and 2*3*4": "<h4>Hi</h4><p><b>b</b> and <em>i</em> and 2*3*4</p>",
        "- a\n- b": "<ul><li>a</li><li>b</li></ul>",
        "```py\nx = 1\n```": "<pre>x = 1</pre>",
        "see https://a.org/x.": "<p>see <a https://a.org/x>https://a.org/x</a>.</p>",
        "[no](javascript:alert(1))": "<p>[no](javascript:alert(1))</p>",
    }
    args = [node, "-e", PAGE_TEST % part, json.dumps(list(said))]
    run = subprocess.run(args, capture_output=True, text=True, check=False, encoding="utf-8")
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == list(said.values())
