"""Share the GPU politely: pause model work while another app (usually a game) is using it.

* `WindowsGpuProbe` reads Windows' per-process "GPU Engine" 3D counters (the numbers Task
  Manager shows), so it sees any app, without a list of games.
* `YieldPolicy` decides with hysteresis: pause after `enter_samples` busy readings in a row,
  resume only after the GPU has been clear for `clear_s`. That stops it from flapping when a
  game briefly idles in a menu.
* `GpuGate` ties it together. On pause it unloads our model from VRAM, so the game gets the
  memory back as well as the compute. Workers call `wait_until_clear()` before every model call.

State is kept in the store's key/value table, so `colony health` and the dashboard can show it.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

from colony.logs import EventLog
from colony.models import ChatMessage, Completion, ModelClient
from colony.store import Store

# Our own inference processes are never "foreign" load.
OURS = frozenset({"ollama", "ollama app", "llama-server", "ollama_llama_server"})
# Nor are apps that draw a lot but are not games: a video in a browser uses a third of the
# GPU for hours and does not suffer from sharing it. Add more with COLONY_GPU_IGNORE.
DESKTOP_APPS = frozenset(
    {
        "brave", "chrome", "msedge", "msedgewebview2", "firefox", "opera", "vivaldi",
        "discord", "slack", "spotify", "teams", "ms-teams", "zoom", "obs64",
        "steamwebhelper", "riot client", "nvidia overlay", "claude", "code", "dwm",
    }
)  # fmt: skip
DEFAULT_IGNORE = OURS | DESKTOP_APPS

_PROBE_PS = r"""
$c = '\GPU Engine(*engtype_3D)\Utilization Percentage'
$s = (Get-Counter $c -ErrorAction SilentlyContinue).CounterSamples
$by = @{}
foreach ($x in $s) {
  if ($x.InstanceName -match 'pid_(\d+)_') {
    $p = [int]$Matches[1]; $by[$p] = $by[$p] + $x.CookedValue } }
$out = foreach ($p in $by.Keys) { if ($by[$p] -ge 0.5) {
  $n = (Get-Process -Id $p -ErrorAction SilentlyContinue).ProcessName
  [pscustomobject]@{ pid = $p; name = $n; pct = [math]::Round($by[$p], 1) } } }
@($out) | ConvertTo-Json -Compress
"""


@dataclass(frozen=True)
class GpuUser:
    pid: int
    name: str
    pct: float


@dataclass(frozen=True)
class GpuSample:
    users: tuple[GpuUser, ...]

    def foreign(self, ignore: frozenset[str] = DEFAULT_IGNORE) -> tuple[GpuUser, ...]:
        return tuple(u for u in self.users if u.name.lower() not in ignore)

    def foreign_pct(self, ignore: frozenset[str] = DEFAULT_IGNORE) -> float:
        return sum(u.pct for u in self.foreign(ignore))

    def top(self, ignore: frozenset[str] = DEFAULT_IGNORE) -> GpuUser | None:
        f = self.foreign(ignore)
        return max(f, key=lambda u: u.pct) if f else None


def parse_probe_output(text: str) -> GpuSample:
    """Parse the probe's JSON. Bad or empty output means 'no data', never 'busy'."""
    text = text.strip()
    if not text:
        return GpuSample(())
    try:
        raw: Any = json.loads(text)
    except ValueError:
        return GpuSample(())
    items = raw if isinstance(raw, list) else [raw]
    users = []
    for it in items:
        if isinstance(it, dict) and "pid" in it and "pct" in it:
            users.append(GpuUser(int(it["pid"]), str(it.get("name") or "?"), float(it["pct"])))
    return GpuSample(tuple(users))


class GpuProbe(Protocol):
    def sample(self) -> GpuSample: ...


class WindowsGpuProbe:
    def __init__(self, timeout_s: float = 15.0):
        self.timeout_s = timeout_s

    def sample(self) -> GpuSample:
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PROBE_PS],
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return GpuSample(())
        return parse_probe_output(proc.stdout)


@dataclass
class YieldPolicy:
    threshold_pct: float = 25.0
    enter_samples: int = 2
    clear_s: float = 60.0
    paused: bool = False
    _busy_streak: int = 0
    _clear_since: float | None = None

    def update(self, foreign_pct: float, now: float) -> bool | None:
        """Feed one reading. Returns True on pause, False on resume, None when unchanged."""
        busy = foreign_pct >= self.threshold_pct
        if not self.paused:
            self._busy_streak = self._busy_streak + 1 if busy else 0
            if self._busy_streak >= self.enter_samples:
                self.paused, self._clear_since = True, None
                return True
            return None
        if busy:
            self._clear_since = None
            return None
        if self._clear_since is None:
            self._clear_since = now
        if now - self._clear_since >= self.clear_s:
            self.paused, self._busy_streak = False, 0
            return False
        return None


@dataclass
class GpuGate:
    store: Store
    log: EventLog
    probe: GpuProbe
    policy: YieldPolicy = field(default_factory=YieldPolicy)
    interval_s: float = 15.0
    ignore: frozenset[str] = DEFAULT_IGNORE
    unload: Callable[[], Iterable[str]] | None = None  # frees our VRAM; returns models unloaded
    sleep: Callable[[float], None] = time.sleep
    _last_sample: float | None = None
    _borrowed: bool = False  # the last reading was another program's
    _paused_at: float | None = None
    _may_run: bool = True

    def tick(self) -> bool:
        """Take a reading if one is due. Returns True when work may run.

        Any busy reading blocks the next model call at once (free). Pausing proper, which
        unloads the model and costs a reload later, needs the policy's consecutive readings.
        """
        now = self.store.clock()
        age = math.inf if self._last_sample is None else now - self._last_sample
        if age < self.interval_s:
            return self._may_run
        # A probe takes 1.6 s, and work waits for it. Colony's programs share the readings of
        # whichever is first, usually the control plane, whose next one may be a moment late.
        shared = read_gpu_state(self.store)
        if shared and shared["ts"] > max(self._last_sample or 0, now - self.interval_s):
            pct, top_name, read_at = shared["foreign_pct"], shared["top"], shared["ts"]
            self._borrowed = True
        elif self._borrowed and age < 1.5 * self.interval_s:
            return self._may_run
        else:
            sample = self.probe.sample()
            pct, top, read_at = sample.foreign_pct(self.ignore), sample.top(self.ignore), now
            top_name = top.name if top else None
            self._borrowed = False
        self._last_sample = read_at
        change = self.policy.update(pct, now)
        if change is True:
            self._paused_at = now
            freed = list(self.unload()) if self.unload else []
            self.log.emit(
                "gpu.yield",
                agent="efficiency",
                foreign_pct=round(pct, 1),
                top=top_name,
                unloaded=freed,
            )
        elif change is False:
            paused_s = round(now - (self._paused_at or now))
            self.log.emit("gpu.resume", agent="efficiency", paused_s=paused_s)
        if not self._borrowed:
            state = {"paused": self.policy.paused, "foreign_pct": round(pct, 1)}
            self.store.kv_set("gpu_state", json.dumps(state | {"top": top_name, "ts": now}))
        self._may_run = not self.policy.paused and pct < self.policy.threshold_pct
        return self._may_run

    def wait_until_clear(self, max_wait_s: float | None = None) -> bool:
        """Block while the GPU is busy. False if `max_wait_s` ran out first."""
        start = self.store.clock()
        while not self.tick():
            if max_wait_s is not None and self.store.clock() - start >= max_wait_s:
                return False
            self.sleep(self.interval_s)
        return True


def default_gate(store: Store, log: EventLog, ollama_url: str) -> GpuGate | None:
    """The gate the CLI and scripts use: on for Windows unless COLONY_GPU_YIELD=0."""
    if os.name != "nt" or os.environ.get("COLONY_GPU_YIELD", "1") == "0":
        return None
    from colony.models import OllamaClient

    client = OllamaClient(ollama_url)
    extra = os.environ.get("COLONY_GPU_IGNORE", "")
    ignore = DEFAULT_IGNORE | {n.strip().lower() for n in extra.split(",") if n.strip()}
    return GpuGate(store, log, WindowsGpuProbe(), ignore=ignore, unload=client.unload_all)


def read_gpu_state(store: Store) -> dict[str, Any] | None:
    raw = store.kv_get("gpu_state")
    return json.loads(raw) if raw else None


@dataclass
class YieldingClient:
    """A model client that waits for its turn before every call: while Colony is paused,
    and while a game has the GPU. For model calls outside a worker (the director, the
    reporter), which otherwise would compete with the game or ignore a pause."""

    inner: ModelClient
    wait: Callable[[], object]

    def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 512,
        temperature: float = 0.0,
        schema: dict[str, Any] | None = None,
    ) -> Completion:
        self.wait()
        return self.inner.chat(
            model, messages, max_tokens=max_tokens, temperature=temperature, schema=schema
        )
