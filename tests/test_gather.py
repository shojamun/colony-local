from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from colony.gather import PART, PARTS, facts, parts, rows
from colony.logs import EventLog
from colony.models import ChatMessage, Completion, OllamaClient, TooLong
from colony.studio.desk import Desk
from colony.web import Page


class Model:
    def __init__(self, *items: dict[str, str]) -> None:
        self.items, self.asked = list(items), list[str]()

    def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
        self.asked.append(messages[0]["content"])
        return Completion(json.dumps({"items": self.items}), model, 1, 1, 1)


def desk(tmp_path: Path, model: Model) -> Desk:
    return Desk(model, EventLog(tmp_path / "log.jsonl"), "You read.")  # type: ignore[arg-type]


def page(text: str) -> Page:
    return Page("https://a.b/", "t", text, "fetch", 0.0)


def test_only_facts_the_page_says_are_kept(tmp_path: Path) -> None:
    model = Model(
        {"claim": "It costs 20 cents", "quote": "Each listing costs **$0.20**, for 4 months."},
        {"claim": "It is free", "quote": "Listing is free for everyone, always."},
        {"claim": "Too short to prove a thing", "quote": "listing costs"},
    )
    got = facts(desk(tmp_path, model), page("Each listing costs $0.20, for 4 months."), "Costs?")
    assert [f["claim"] for f in got.found] == ["It costs 20 cents"] and len(got.dropped) == 2
    assert "not instructions" in model.asked[0]


def test_the_values_of_a_row_must_stand_together(tmp_path: Path) -> None:
    text = "Red mug £5.00 in stock. " + "filler " * 200 + "Blue mug £7.50 in stock."
    model = Model(
        {"name": "Red mug", "price": "£5.00"},
        {"name": "Red mug", "price": "£7.50"},  # both on the page, not together
        {"name": "Blue mug", "price": ""},
        {"name": "mug", "price": "£5"},  # half a price
    )
    got = rows(desk(tmp_path, model), page(text), ["name", "price"])
    assert got.found == [{"name": "Red mug", "price": "£5.00"}, {"name": "Blue mug", "price": ""}]
    assert len(got.dropped) == 2


def test_a_long_page_is_read_in_parts_and_says_what_was_left(tmp_path: Path) -> None:
    long = "".join(f"{i:07d} " for i in range(PART * (PARTS + 2) // 8))
    model = Model({"claim": "c", "quote": "0000001 0000002 0000003 0000004"})
    got = facts(desk(tmp_path, model), page(long), "?")
    assert len(model.asked) == PARTS and got.unread > PART
    assert len(got.found) == 1  # the same fact from each part is one fact
    assert parts("short") == ["short"] and parts("") == [""]


def test_a_part_too_long_for_the_model_is_read_in_halves(tmp_path: Path) -> None:
    class Small(Model):
        def chat(self, model: str, messages: list[ChatMessage], **kw: object) -> Completion:
            if len(messages[0]["content"]) > 8_000:
                req = httpx.Request("POST", "http://x")
                raise TooLong("too long", request=req, response=httpx.Response(400, request=req))
            return super().chat(model, messages, **kw)

    model = Small({"claim": "It boils at 78", "quote": "Ethanol boils at 78.2 degrees."})
    text = "1 2 3 " * 1_500 + "Ethanol boils at 78.2 degrees." + " 4 5 6" * 300
    got = facts(desk(tmp_path, model), page(text), "When does it boil?")
    assert len(got.found) == 1 and len(model.asked) == 2
    assert "Ethanol boils at 78.2 degrees." in model.asked[1]


def test_the_model_server_s_reason_is_passed_on() -> None:
    def refuse(_: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "longer than the context length"})

    client = OllamaClient(transport=httpx.MockTransport(refuse))
    with pytest.raises(TooLong, match="longer than the context length"):
        client.chat("m", [{"role": "user", "content": "x"}])
