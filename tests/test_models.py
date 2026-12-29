from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from colony.evals import CASES, run_case
from colony.models import (
    ChatMessage,
    Completion,
    MissingFixture,
    OllamaClient,
    RecordingClient,
    ReplayClient,
    request_key,
    strip_thinking,
)

MSGS: list[ChatMessage] = [{"role": "user", "content": "hello"}]


class CannedClient:
    """Answers each eval prompt with a fixed string; counts calls."""

    def __init__(self, answers: dict[str, str]) -> None:
        self.answers = answers
        self.calls = 0

    def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 512,
        temperature: float = 0.0,
        schema: dict[str, Any] | None = None,
    ) -> Completion:
        self.calls += 1
        text = self.answers.get(messages[-1]["content"], "?")
        return Completion(text, model, 10, 5, 50)


def test_ollama_client_parses_response() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        assert body["stream"] is False and body["options"]["num_predict"] == 32
        assert body["options"]["num_ctx"] == 8192  # room for a long prompt and reply
        return httpx.Response(
            200, json={"message": {"content": "hi"}, "prompt_eval_count": 7, "eval_count": 2}
        )

    c = OllamaClient(transport=httpx.MockTransport(handler))
    out = c.chat("m", MSGS, max_tokens=32)
    assert (out.text, out.tokens_in, out.tokens_out) == ("hi", 7, 2)


def test_a_schema_and_pictures_reach_ollama() -> None:
    sent: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return httpx.Response(200, json={"message": {"content": "{}"}})

    c = OllamaClient(transport=httpx.MockTransport(handler))
    shape = {"type": "object"}
    c.chat("m", [{"role": "user", "content": "look", "images": ["aGk="]}], schema=shape)
    c.chat("m", MSGS)
    assert sent[0]["format"] == shape and sent[0]["messages"][0]["images"] == ["aGk="]
    assert "format" not in sent[1]
    assert request_key("m", MSGS, 1, 0.0) != request_key("m", MSGS, 1, 0.0, shape)


def test_ollama_client_timing_and_think() -> None:
    sent: list[dict[str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return httpx.Response(
            200,
            json={
                "message": {"content": "391"},
                "eval_count": 100,
                "eval_duration": 500_000_000,  # ns
                "load_duration": 14_000_000_000,
                "done_reason": "length",
            },
        )

    t = httpx.MockTransport(handler)
    out = OllamaClient(transport=t, think=False).chat("m", MSGS)
    assert sent[0]["think"] is False
    assert (out.load_ms, out.gen_ms, out.truncated) == (14_000, 500, True)
    assert out.gen_tokens_per_s == 200.0  # load time doesn't count against speed
    OllamaClient(transport=t).chat("m", MSGS)
    assert "think" not in sent[1]  # default leaves the model's own behavior


def test_ollama_client_raises_on_http_error() -> None:
    c = OllamaClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(httpx.HTTPStatusError):
        c.chat("m", MSGS)


def test_record_then_replay(tmp_path: Path) -> None:
    inner = CannedClient({"hello": "world"})
    rec = RecordingClient(inner, tmp_path)
    first = rec.chat("m", MSGS)
    replayed = ReplayClient(tmp_path).chat("m", MSGS)
    assert replayed == first and inner.calls == 1


def test_replay_missing_fixture_is_loud(tmp_path: Path) -> None:
    with pytest.raises(MissingFixture):
        ReplayClient(tmp_path).chat("m", MSGS)
    # a different parameter is a different request
    RecordingClient(CannedClient({}), tmp_path).chat("m", MSGS, max_tokens=10)
    with pytest.raises(MissingFixture):
        ReplayClient(tmp_path).chat("m", MSGS, max_tokens=11)


def test_strip_thinking() -> None:
    assert strip_thinking("<think>hmm\nok</think>\n391") == "391"


def test_eval_checks_accept_good_and_reject_bad() -> None:
    good = {
        CASES[0].prompt: '```json\n{"city": "Paris", "country": "France"}\n```',
        CASES[1].prompt: "<think>17*23</think>391",
        CASES[2].prompt: "Negative.",
        CASES[3].prompt: "`ERR-4821`",
        CASES[4].prompt: "READY",
    }
    client = CannedClient(good)
    assert all(run_case(client, "m", c).passed for c in CASES)
    bad = CannedClient({c.prompt: "I think the answer is maybe 42" for c in CASES})
    assert not any(run_case(bad, "m", c).passed for c in CASES)


def test_the_longest_reply_still_leaves_room_for_the_prompt() -> None:
    """A reply past the context makes Ollama drop the start of the conversation, spec
    included. Art prompts run to about 2000 tokens."""
    from colony.jobs import JobInput
    from colony.models import NUM_CTX
    from colony.pipeline import MAX_BUDGET

    assert MAX_BUDGET + 2048 <= NUM_CTX
    assert JobInput.model_fields["max_tokens"].metadata[-1].le <= MAX_BUDGET  # type: ignore[attr-defined]


@pytest.mark.parametrize("in_memory", ["other", "m"])
def test_a_model_that_keeps_the_memory_for_good_is_sent_out(in_memory: str) -> None:
    """A test that was broken off left one so, and every call to the other waited for ever."""
    loaded, sent = [in_memory], list[str]()

    def ollama(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": n} for n in loaded]})
        if request.url.path == "/api/generate":
            loaded.clear()
            return httpx.Response(200, json={})
        if loaded:
            raise httpx.ReadTimeout("waiting for memory", request=request)
        return httpx.Response(200, json={"message": {"content": "hi"}})

    client = OllamaClient(transport=httpx.MockTransport(ollama))
    if in_memory == "other":
        assert client.chat("m", [{"role": "user", "content": "hi"}]).text == "hi"
        return
    with pytest.raises(httpx.ReadTimeout):  # it is there, and only slow
        client.chat("m", [{"role": "user", "content": "hi"}])
    assert "/api/generate" not in sent
