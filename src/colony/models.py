"""Model clients.

* OllamaClient talks to the local inference server.
* RecordingClient wraps a real client and saves every response as a fixture.
* ReplayClient serves those fixtures, so tests are fast, free and give the same answer
  every run. A request with no fixture fails loudly instead of silently calling a model.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, NotRequired, Protocol, TypedDict

import httpx


class ChatMessage(TypedDict):
    role: str
    content: str
    images: NotRequired[list[str]]  # base64, for models that can see


@dataclass(frozen=True)
class Completion:
    text: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int  # wall clock, including any model load
    load_ms: int = 0  # time spent loading weights into VRAM (0 when already loaded)
    gen_ms: int = 0  # time spent generating output tokens
    truncated: bool = False  # hit max_tokens before finishing

    @property
    def gen_tokens_per_s(self) -> float:
        return self.tokens_out / (self.gen_ms / 1000) if self.gen_ms else 0.0


class Listener(Protocol):
    """Whoever follows a reply while it is written, and may end it by raising from `check`."""

    def check(self) -> None: ...
    def hear(self, raw: str) -> None: ...


class ModelClient(Protocol):
    def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 512,
        temperature: float = 0.0,
        schema: dict[str, Any] | None = None,
    ) -> Completion: ...


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def strip_thinking(text: str) -> str:
    """Drop <think>...</think> blocks some local models emit before the answer."""
    return _THINK_RE.sub("", text).strip()


def request_key(
    model: str,
    messages: list[ChatMessage],
    max_tokens: int,
    temperature: float,
    schema: dict[str, Any] | None = None,
) -> str:
    extra = {"schema": schema} if schema is not None else {}
    payload = json.dumps(
        {"model": model, "messages": messages, "max_tokens": max_tokens, "t": temperature, **extra},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


# One context size for every call: Ollama reloads a model whenever it changes. Its default,
# 4096, is too small for art builds (a 2000-token prompt plus a 3500-token reply): it then
# shifts the context mid-reply and drops the first half, the spec included (run 6 logs).
NUM_CTX = 8192

# The local models Colony uses. Replacing one starts here; docs/MODELS.md says how to compare.
# Jobs on the queue. On the same 12 real ones it finished 12 in 4.9 min, where qwen3:8b finished 9
# in 8.2 (Colony's own experiments, confirmed 2026-12-23).
WORKER_MODEL = "qwen3:14b"
# management, reviews, art, and retries of failed work. It must read images: leads and the
# reviewer look at the art.
SMART_MODEL = "gemma4:12b"
# a second opinion on what the smart one made: not better, but wrong about other things
SECOND_MODEL = "qwen3:14b"
# Loading takes 25 to 35 s, and by default a model is gone 5 minutes after its last call, so most
# requests began with it. A game still gets the memory at once: see `gpu`.
KEEP_ALIVE = "30m"


class TooLong(httpx.HTTPStatusError):
    """The prompt doesn't fit the model's context window."""


class OllamaClient:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        timeout_s: float = 300.0,
        transport: httpx.BaseTransport | None = None,
        think: bool | None = None,
        num_ctx: int = NUM_CTX,
        live: Listener | None = None,
    ):
        """`think`: None leaves the model's default; False asks thinking models to skip their
        separate reasoning phase (cheaper and faster for simple worker tasks). `num_ctx`: the
        context window; smaller takes less VRAM and may run faster, but cuts long prompts.
        `live`: gets each reply as it is written."""
        self._http = httpx.Client(base_url=base_url, timeout=timeout_s, transport=transport)
        self.think = think
        self.num_ctx = num_ctx
        self.live = live

    def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 512,
        temperature: float = 0.0,
        schema: dict[str, Any] | None = None,
    ) -> Completion:
        start = time.perf_counter()
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": self.live is not None,
            "keep_alive": KEEP_ALIVE,
            "options": {
                "num_predict": max_tokens,
                "temperature": temperature,
                "num_ctx": self.num_ctx,
            },
        }
        if schema is not None:  # Ollama then writes nothing but JSON of this shape
            payload["format"] = schema
        if self.think is not None:
            payload["think"] = self.think
        try:
            data = self._ask(payload)
        except httpx.ReadTimeout:
            # After a request is broken off, Ollama can count its model as busy for good, and one
            # that needs the memory is never loaded. Asked to unload it, it does.
            if model in self.loaded_models() or not self.unload_all():
                raise
            data = self._ask(payload)
        ns_to_ms = 1_000_000
        return Completion(
            text=str(data.get("message", {}).get("content", "")),
            model=model,
            tokens_in=int(data.get("prompt_eval_count", 0)),
            tokens_out=int(data.get("eval_count", 0)),
            latency_ms=int((time.perf_counter() - start) * 1000),
            load_ms=int(data.get("load_duration", 0)) // ns_to_ms,
            gen_ms=int(data.get("eval_duration", 0)) // ns_to_ms,
            truncated=data.get("done_reason") == "length",
        )

    def _ask(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._streamed(payload, self.live) if self.live else self._whole(payload)

    def _whole(self, payload: dict[str, Any]) -> dict[str, Any]:
        resp = self._http.post("/api/chat", json=payload)
        _refuse(resp)
        data: dict[str, Any] = resp.json()
        return data

    def _streamed(self, payload: dict[str, Any], live: Listener) -> dict[str, Any]:
        """The same reply, piece by piece. Leaving early makes Ollama stop writing."""
        live.check()
        said: list[str] = []
        with self._http.stream("POST", "/api/chat", json=payload) as resp:
            if resp.is_error:
                resp.read()
            _refuse(resp)
            for line in resp.iter_lines():
                live.check()
                if not line.strip():
                    continue
                data: dict[str, Any] = json.loads(line)
                if "error" in data:  # it failed after a good start
                    raise httpx.RemoteProtocolError(f"{payload['model']}: {data['error']}")
                said.append(str(data.get("message", {}).get("content", "")))
                live.hear("".join(said))
                if data.get("done"):
                    return {**data, "message": {"content": "".join(said)}}
        raise httpx.RemoteProtocolError(f"{payload['model']} stopped in the middle of a reply")

    def load(self, model: str) -> None:
        """Get a model into memory before it is needed, as it will be used."""
        options = {"num_ctx": self.num_ctx}  # another size would load it again
        asked = {"model": model, "messages": [], "keep_alive": KEEP_ALIVE, "options": options}
        _refuse(self._http.post("/api/chat", json=asked))

    def loaded_models(self) -> list[str]:
        resp = self._http.get("/api/ps")
        resp.raise_for_status()
        return [str(m["name"]) for m in resp.json().get("models", [])]

    def unload_all(self) -> list[str]:
        """Evict every loaded model from VRAM (keep_alive 0). Returns what was unloaded."""
        names = self.loaded_models()
        for name in names:
            self._http.post(
                "/api/generate", json={"model": name, "keep_alive": 0}
            ).raise_for_status()
        return names

    def close(self) -> None:
        self._http.close()


def _refuse(resp: httpx.Response) -> None:
    if resp.is_error:  # the status alone doesn't say what was wrong
        why = f"{resp.status_code}: {resp.text[:300]}"
        kind = TooLong if "context length" in resp.text else httpx.HTTPStatusError
        raise kind(why, request=resp.request, response=resp)


class MissingFixture(LookupError):
    pass


class ReplayClient:
    def __init__(self, fixtures_dir: str | Path):
        self.dir = Path(fixtures_dir)

    def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 512,
        temperature: float = 0.0,
        schema: dict[str, Any] | None = None,
    ) -> Completion:
        key = request_key(model, messages, max_tokens, temperature, schema)
        path = self.dir / f"{key}.json"
        if not path.exists():
            raise MissingFixture(f"no recorded response for {model} (key {key}); record it")
        data = json.loads(path.read_text(encoding="utf-8"))
        return Completion(**data["completion"])


class RecordingClient:
    def __init__(self, inner: ModelClient, fixtures_dir: str | Path):
        self.inner = inner
        self.dir = Path(fixtures_dir)
        self.dir.mkdir(parents=True, exist_ok=True)

    def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 512,
        temperature: float = 0.0,
        schema: dict[str, Any] | None = None,
    ) -> Completion:
        out = self.inner.chat(
            model, messages, max_tokens=max_tokens, temperature=temperature, schema=schema
        )
        key = request_key(model, messages, max_tokens, temperature, schema)
        record = {"request": {"model": model, "messages": messages}, "completion": asdict(out)}
        (self.dir / f"{key}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        return out
