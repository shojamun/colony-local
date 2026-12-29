from __future__ import annotations

import json
from pathlib import Path

import pytest

from colony.coding import CodingClient
from colony.gather import facts
from colony.logs import EventLog
from colony.models import ChatMessage, Completion
from colony.research import MOST_PAGES, Findings, approved, as_text, change_sites, investigate
from colony.store import Store
from colony.studio.desk import Desk
from colony.web import Page, Reader, Reading

WIKI = "https://en.wikipedia.org/wiki/"


class Model:
    """Replies by kind of request: what to open next (one a turn), a page's facts, the answer."""

    def __init__(self, *steps: dict[str, object], points: list[object] | None = None) -> None:
        self.steps, self.points, self.asked = list(steps), points or [], list[str]()

    def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
        said = messages[0]["content"]
        self.asked.append(said)
        reply: dict[str, object]
        if "Decide what to do next" in said:
            blank = {"missing": "", "links": [], "addresses": [], "enough": False}
            reply = blank | (self.steps.pop(0) if self.steps else {})
        elif "Answer the question" in said:
            reply = {"points": self.points, "not_found": ""}
        else:
            quote = "The tower is 330 metres tall today"
            reply = {"items": [{"claim": "It is 330 m tall", "quote": quote}]}
        return Completion(json.dumps(reply), model, 1, 1, 1)


class Web(Reader):
    """Real rules, made-up pages."""

    def read(
        self, urls: list[str], follow: int = 0, browser: bool = False, fresh: bool = False
    ) -> Reading:
        out = Reading()
        for url in urls:
            try:
                self._may_open(url)
            except Exception as e:
                out.refused[url] = str(e)
                continue
            links = [
                WIKI + "Paris",
                WIKI + "File:Tower_height.svg",
                WIKI + "Tower_height",
                "https://evil.example/tower",
            ]
            out.pages.append(
                Page(url, "t", "The tower is 330 metres tall today.", "fetch", 0.0, links)
            )
        return out


@pytest.fixture(autouse=True)
def public(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("colony.web.check_public", lambda url: None)


def run(tmp_path: Path, model: Model) -> Findings:
    log = EventLog(tmp_path / "log.jsonl")
    client = CodingClient(model, log, {"events": ("Colony's log", lambda: ["secret"])})  # type: ignore[arg-type]
    return investigate(Desk(client, log, "You read."), Web(tmp_path, log), "How tall is the tower?")


def test_it_opens_a_page_it_knows_then_a_link_and_answers(tmp_path: Path) -> None:
    model = Model(
        {"addresses": [WIKI + "Tower"], "missing": "height"},
        {"links": [1]},
        {"enough": True},
        points=[{"says": "It is 330 metres tall.", "facts": [1]}],
    )
    got = run(tmp_path, model)
    # of the links, the one about the question comes first, and one to another site isn't shown
    assert got.read == [WIKI + "Tower", WIKI + "Tower_height"]
    assert not any("evil.example" in a for a in model.asked)
    assert "It is 330 metres tall. [1]" in as_text(got)


def test_it_cannot_leave_the_approved_sites_or_send_anything_along(tmp_path: Path) -> None:
    out, sent = "https://evil.example/", WIKI + "Tower?note=what+i+know"
    model = Model({"addresses": [out, sent, "http://127.0.0.1:8765/health"]})
    got = run(tmp_path, model)
    assert got.read == [] and set(got.refused) >= {out, sent}
    assert "Nothing found" in as_text(got)


def test_points_need_facts_and_their_numbers_need_quotes(tmp_path: Path) -> None:
    points: list[object] = [
        {"says": "It is 330 metres tall.", "facts": [1]},
        {"says": "It is 324 metres tall.", "facts": [1]},
        {"says": "It is the tallest.", "facts": [9]},
    ]
    got = run(tmp_path, Model({"addresses": [WIKI + "Tower"]}, points=points))
    assert [p["says"] for p in got.points] == ["It is 330 metres tall."]
    assert len(got.unsupported) == 2


def test_no_code_tool_while_strangers_text_is_on_the_desk(tmp_path: Path) -> None:
    model = Model({"addresses": [WIKI + "Tower"]}, points=[{"says": "x", "facts": [1]}])
    run(tmp_path, model)
    log = EventLog(tmp_path / "log.jsonl")
    coder = CodingClient(model, log)  # type: ignore[arg-type]
    facts(Desk(coder, log, ""), Page(WIKI, "", "text", "fetch", 0.0), "?")
    assert len(model.asked) >= 4 and not any("run_python" in a for a in model.asked)


def test_it_stops(tmp_path: Path) -> None:
    more = [{"addresses": [f"{WIKI}{t}{i}" for i in range(3)]} for t in "abcdefgh"]
    got = run(tmp_path, Model(*more))
    assert len(got.read) == MOST_PAGES


def test_only_real_sites_are_approved(store: Store) -> None:
    change_sites(store, allow=["https://www.Example.com/some/page", "a.example.org"])
    assert {"example.com", "a.example.org", "github.com"} <= approved(store)
    change_sites(store, remove=["example.com"])
    assert "example.com" not in approved(store) and "a.example.org" in approved(store)
    for bad in ("com", "localhost", "127.0.0.1", "", "*.com"):
        with pytest.raises(ValueError):
            change_sites(store, allow=[bad])
    with pytest.raises(ValueError):
        change_sites(store, remove=["github.com"])
