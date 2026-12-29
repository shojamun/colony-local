from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from colony.gpu import (
    GpuGate,
    GpuSample,
    GpuUser,
    YieldPolicy,
    parse_probe_output,
    read_gpu_state,
)
from colony.logs import EventLog, read_events
from colony.models import OllamaClient
from colony.pipeline import run_job
from colony.store import Store

GAME = GpuSample((GpuUser(22292, "ffxiv_dx11", 91.6), GpuUser(604, "llama-server", 40.0)))
OURS_ONLY = GpuSample((GpuUser(604, "llama-server", 95.0), GpuUser(7592, "explorer", 1.0)))
IDLE = GpuSample(())


class ScriptedProbe:
    def __init__(self, *samples: GpuSample) -> None:
        self.samples = list(samples)

    def sample(self) -> GpuSample:
        return self.samples.pop(0) if len(self.samples) > 1 else self.samples[0]


def test_parse_probe_output() -> None:
    one = parse_probe_output('{"pid":22292,"name":"ffxiv_dx11","pct":91.6}')
    assert one.users == (GpuUser(22292, "ffxiv_dx11", 91.6),)
    many = parse_probe_output('[{"pid":1,"name":"a","pct":2},{"pid":2,"name":null,"pct":3}]')
    assert [u.name for u in many.users] == ["a", "?"]
    for junk in ("", "not json", "[]", '[{"oops":1}]'):
        assert parse_probe_output(junk).users == ()  # no data is never "busy"


def test_our_own_inference_is_not_foreign() -> None:
    assert OURS_ONLY.foreign_pct() == 1.0
    assert GAME.foreign_pct() == 91.6 and GAME.top() == GpuUser(22292, "ffxiv_dx11", 91.6)


def test_a_browser_video_is_not_a_game() -> None:
    video = GpuSample((GpuUser(8728, "brave", 36.9), GpuUser(8244, "Discord", 4.0)))
    assert video.foreign_pct() == 0.0
    both = GpuSample((*video.users, GpuUser(9, "TFTClient-Win64-Shipping", 80.0)))
    assert both.foreign_pct() == 80.0 and both.top() == GpuUser(9, "TFTClient-Win64-Shipping", 80.0)


def test_policy_hysteresis() -> None:
    p = YieldPolicy(threshold_pct=25, enter_samples=2, clear_s=60)
    assert p.update(90, 0) is None  # one busy reading isn't enough
    assert p.update(5, 15) is None  # streak broken
    assert p.update(90, 30) is None
    assert p.update(90, 45) is True  # two in a row: pause
    assert p.update(5, 60) is None  # clear, but not for long enough
    assert p.update(90, 75) is None  # busy again resets the clear timer
    assert p.update(5, 90) is None
    assert p.update(5, 149) is None
    assert p.update(5, 150) is False  # clear for 60 s: resume


def make_gate(
    store: Store, log: EventLog, clock, probe: ScriptedProbe
) -> tuple[GpuGate, list[str]]:
    unloaded: list[str] = []

    def unload() -> list[str]:
        unloaded.append("qwen3:8b")
        return ["qwen3:8b"]

    gate = GpuGate(
        store,
        log,
        probe,
        policy=YieldPolicy(enter_samples=2, clear_s=30),
        interval_s=15,
        unload=unload,
        sleep=clock.advance,
    )
    return gate, unloaded


def test_gate_pauses_unloads_once_and_resumes(store: Store, log: EventLog, clock) -> None:
    probe = ScriptedProbe(GAME, GAME, GAME, GAME, IDLE, IDLE, IDLE, IDLE)
    gate, unloaded = make_gate(store, log, clock, probe)
    assert gate.wait_until_clear() is True
    assert unloaded == ["qwen3:8b"]  # VRAM handed back to the game exactly once
    events = [e for e in read_events(log.path)[0] if e["event"].startswith("gpu.")]
    assert [e["event"] for e in events] == ["gpu.yield", "gpu.resume"]
    assert events[0]["top"] == "ffxiv_dx11" and events[1]["paused_s"] >= 30
    state = read_gpu_state(store)
    assert state is not None and state["paused"] is False


def test_gate_gives_up_after_max_wait(store: Store, log: EventLog, clock) -> None:
    gate, _ = make_gate(store, log, clock, ScriptedProbe(GAME))
    assert gate.wait_until_clear(max_wait_s=120) is False
    state = read_gpu_state(store)
    assert state is not None and state["paused"] is True and state["top"] == "ffxiv_dx11"


def test_gate_samples_at_most_once_per_interval(store: Store, log: EventLog, clock) -> None:
    probe = ScriptedProbe(IDLE)
    calls = 0
    original = probe.sample

    def counting() -> GpuSample:
        nonlocal calls
        calls += 1
        return original()

    probe.sample = counting  # type: ignore[method-assign]
    gate, _ = make_gate(store, log, clock, probe)
    for _ in range(5):
        assert gate.tick()
    assert calls == 1  # the probe costs ~2 s of PowerShell, so it must be rate-limited


def test_pipeline_waits_for_the_game(store: Store, log: EventLog, clock, tmp_path: Path) -> None:
    from tests.test_pipeline import GOOD, JOB, Scripted

    gate, _ = make_gate(store, log, clock, ScriptedProbe(GAME, GAME, IDLE, IDLE, IDLE, IDLE))
    report = run_job(
        JOB,
        client=Scripted(GOOD),
        model="m",
        store=store,
        log=log,
        workspaces=tmp_path,
        gate=gate,
    )
    names = [e["event"] for e in read_events(log.path)[0]]
    assert report.stage.value == "done"
    assert names.index("gpu.resume") < names.index("model.call")  # no model call while paused


def test_unload_all_evicts_loaded_models() -> None:
    posts: list[dict[str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}]})
        posts.append(json.loads(req.content))
        return httpx.Response(200, json={})

    assert OllamaClient(transport=httpx.MockTransport(handler)).unload_all() == ["qwen3:8b"]
    assert posts == [{"model": "qwen3:8b", "keep_alive": 0}]


def test_one_spike_blocks_but_does_not_unload(store: Store, log: EventLog, clock) -> None:
    gate, unloaded = make_gate(store, log, clock, ScriptedProbe(GAME, IDLE))
    assert gate.tick() is False  # don't start a model call into a busy GPU
    clock.advance(15)
    assert gate.tick() is True  # spike gone, never paused
    assert unloaded == []  # no unload, so no 17 s reload either
    assert not any(e["event"].startswith("gpu.") for e in read_events(log.path)[0])


def test_yielding_client_waits_for_the_game_before_each_call() -> None:
    from colony.gpu import YieldingClient
    from colony.models import Completion

    order: list[str] = []

    class Gate:
        def wait_until_clear(self, max_wait_s: float | None = None) -> bool:
            order.append("wait")
            return True

    class Model:
        def chat(self, model, messages, *, max_tokens=512, temperature=0.0, schema=None):  # type: ignore[no-untyped-def]
            order.append("call")
            return Completion("ok", model, 1, 1, 1)

    client = YieldingClient(Model(), Gate().wait_until_clear)  # type: ignore[arg-type]
    assert client.chat("m", [{"role": "user", "content": "hi"}]).text == "ok"
    assert order == ["wait", "call"]


def test_programs_share_one_reading(store: Store, log: EventLog, clock) -> None:
    """A probe holds up a model call for 1.6 s, and the control plane takes one anyway."""
    theirs, _ = make_gate(store, log, clock, ScriptedProbe(IDLE, IDLE, GAME, GAME, GAME))
    probe = ScriptedProbe(IDLE)
    ours, unloaded = make_gate(store, log, clock, probe)
    probe.sample = lambda: pytest.fail("took a reading of its own")  # type: ignore[method-assign]
    assert theirs.tick() and ours.tick()
    clock.advance(16)
    assert ours.tick()  # theirs is a moment late: no reason to probe
    assert theirs.tick() and ours.tick()
    clock.advance(16)
    theirs.tick()
    assert ours.tick() is False  # the game is seen through their reading
    clock.advance(16)
    theirs.tick()
    assert ours.tick() is False and unloaded == ["qwen3:8b"]


def test_a_gate_probes_itself_when_the_others_stop(store: Store, log: EventLog, clock) -> None:
    theirs, _ = make_gate(store, log, clock, ScriptedProbe(IDLE))
    ours, _ = make_gate(store, log, clock, ScriptedProbe(GAME))
    assert theirs.tick() and ours.tick()
    clock.advance(23)
    assert ours.tick() is False
