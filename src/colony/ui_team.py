"""The UI team: keeps the dashboard easy to use, on the phone as much as on the PC.

* **The inspector** (code) opens the real dashboard in the installed Edge without a window,
  at phone, tablet and desktop size, and measures what a person would struggle with: tiny
  or faint text, buttons too small to tap, missing labels, sideways scrolling, script
  errors, slow loading. The measuring happens in `static/inspect.html`.
* **The designer** tunes the theme (`floor.theme`): sizes, spacing and text colours, as
  validated data. Its first try is computed (`legible`); a local model takes over when that
  isn't enough. A new theme is inspected before it is used and kept only
  if it has fewer problems and nothing got worse, so no one's opinion decides.
* What a theme can't fix becomes a proposal on the board, for the system tier to build. It
  carries the measured places and no drafted design: a model that can't see the page made
  those up.

An inspection costs about 20 s of CPU and no model call. It runs once a day, and whenever
the page itself has changed.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from colony import proposals
from colony.coding import acting
from colony.floor import theme
from colony.floor.art import contrast
from colony.logs import EventLog
from colony.models import SMART_MODEL, ChatMessage, ModelClient, strip_thinking
from colony.policy import check_inspect_url, check_path
from colony.proposals import Signal
from colony.schemas import Role
from colony.store import Store

EVERY_S = 24 * 3600.0
TRIES = 3
TIMEOUT_S = 90.0
SLOW_MS = 3000
LONGER = 1.5  # readable text needs room, but no view may get more than this much longer
KINDS = ("small_text", "low_contrast", "small_targets", "unlabelled", "overflow", "errors", "slow")
THEME_FIXES = ("small_text", "low_contrast", "small_targets", "overflow")
PENDING_KEY, RESULT_KEY = "ui:pending", "ui:result"
LATEST_KEY, LAST_KEY, CHANGES_KEY = "ui:latest", "ui:last", "ui:changes"

Found = list[str]


class View(BaseModel):
    small_text: Found = Field(max_length=5000)
    low_contrast: Found = Field(max_length=5000)
    small_targets: Found = Field(max_length=5000)
    unlabelled: Found = Field(max_length=5000)
    overflow_px: int = Field(ge=0)
    screens: float = Field(ge=0)


class Size(BaseModel):
    ready_ms: int | None
    errors: Found = Field(max_length=100)
    views: dict[str, View]


class Inspection(BaseModel):
    sizes: dict[str, Size] = Field(min_length=1, max_length=5)

    def counts(self) -> dict[str, dict[str, int]]:
        """Problems per size and kind, over every view."""
        out = {}
        for name, size in self.sizes.items():
            c = {k: sum(len(getattr(v, k)) for v in size.views.values()) for k in KINDS[:4]}
            c["overflow"] = sum(1 for v in size.views.values() if v.overflow_px > 1)
            c["errors"] = len(size.errors)
            c["slow"] = int(size.ready_ms is None or size.ready_ms > SLOW_MS)
            out[name] = c
        return out

    def total(self) -> int:
        return sum(sum(c.values()) for c in self.counts().values())

    def examples(self, kind: str, n: int = 5) -> list[str]:
        """The most common places a problem shows up, each with its screen size and view."""
        if kind == "errors":
            return [f"{s}: {e}" for s, size in self.sizes.items() for e in size.errors][:n]
        if kind == "slow":
            return [f"{s}: {size.ready_ms} ms until live" for s, size in self.sizes.items()][:n]
        if kind == "overflow":
            return [
                f"{s}, {v}: {view.overflow_px} px too wide"
                for s, size in self.sizes.items()
                for v, view in size.views.items()
                if view.overflow_px > 1
            ][:n]
        seen: Counter[tuple[str, str]] = Counter()
        sample: dict[tuple[str, str], str] = {}
        for s, size in self.sizes.items():
            for v, view in size.views.items():
                for item in getattr(view, kind):
                    where = (f"{s}, {v}", item.split(' "')[0])
                    seen[where] += 1
                    sample.setdefault(where, item)
        return [f"{w[0]}: {sample[w]} ({c}x)" for w, c in seen.most_common(n)]


def worse(now: Inspection, cand: Inspection, start: Inspection) -> list[str]:
    """What the candidate makes worse. Empty means nothing. Length is compared with the page
    at the start, so several small steps can't add up to a very long page."""
    a, b = now.counts(), cand.counts()
    out = [
        f"{kind} on {size} went from {a[size][kind]} to {n}"
        for size, kinds in b.items()
        for kind, n in kinds.items()
        if size in a and n > a[size][kind]
    ]
    for size, s in cand.sizes.items():
        for name, view in s.views.items():
            before = start.sizes[size].views.get(name) if size in start.sizes else None
            if before and view.screens > max(1.0, before.screens) * LONGER:
                out.append(
                    f"the {name} view on {size} got much longer: "
                    f"{before.screens} to {view.screens} screens"
                )
    return out


# --- the inspector ----------------------------------------------------------------------------


def receive(store: Store, run: str, found: Inspection) -> bool:
    """Called by the API with what the page measured."""
    if not run or run != store.kv_get(PENDING_KEY):
        return False
    store.kv_set(RESULT_KEY, json.dumps({"run": run, "found": found.model_dump()}))
    store.kv_set(PENDING_KEY, "")
    return True


def find_browser() -> str | None:
    known = (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    )
    return next((p for p in known if Path(p).exists()), None) or shutil.which("microsoft-edge")


@dataclass
class Inspector:
    store: Store
    base_url: str = "http://127.0.0.1:8765"
    timeout_s: float = TIMEOUT_S

    def run(self, candidate: bool = False) -> Inspection:
        browser = find_browser()
        if browser is None:
            raise RuntimeError("the UI inspector needs Microsoft Edge, which isn't installed")
        run = secrets.token_hex(8)
        url = f"{self.base_url}/dashboard/inspect?run={run}" + ("&ui=candidate" * candidate)
        check_inspect_url(Role.UI_INSPECTOR, url)
        self.store.kv_set(PENDING_KEY, run)
        # a profile of its own: never the user's tabs, history or sign-ins
        with tempfile.TemporaryDirectory(prefix="colony-ui-", ignore_cleanup_errors=True) as prof:
            flags = ["--headless=new", "--disable-gpu", "--no-first-run", "--disable-extensions"]
            proc = subprocess.Popen(
                [browser, *flags, f"--user-data-dir={prof}", "--window-size=1400,1200", url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                return self._wait(run)
            finally:
                self._stop(proc, prof)

    def _wait(self, run: str) -> Inspection:
        end = time.monotonic() + self.timeout_s
        while time.monotonic() < end:
            raw = self.store.kv_get(RESULT_KEY)
            if raw and (got := json.loads(raw))["run"] == run:
                return Inspection.model_validate(got["found"])
            time.sleep(0.5)
        raise TimeoutError("the dashboard did not answer the UI inspector; is `serve` running?")

    @staticmethod
    def _stop(proc: subprocess.Popen[bytes], profile: str) -> None:
        proc.kill()
        if sys.platform == "win32":
            # Edge hands over to a new process and exits, so stopping the one we started is not
            # enough. The profile folder's random name is in all of ours and in no one else's.
            name = Path(profile).name
            find = f"name='msedge.exe' and commandline like '%{name}%'"
            script = f'Get-CimInstance Win32_Process -Filter "{find}"'
            script += " | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -EA 0 }"
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", script],
                capture_output=True,
                check=False,
                timeout=30,
            )
        proc.wait(timeout=10)


# --- the designer -----------------------------------------------------------------------------

_DESIGNER = """You are the interface designer of Colony, a dark pixel-art dashboard used on a
phone and a PC. These problems were measured in the real page:

{problems}

The theme now: {now}

Limits: text_px 12-18, small_px 10-16 and not above text_px, tap_px 20-48, gap_px 4-20,
line 1.2-1.8. Colours are #rrggbb on a very dark panel ({panel}).
What counts as a problem: text under 12 px, contrast under 4.5 to 1, buttons under 24 px
high (44 on a phone; tap_px applies to the phone only). Contrast now: {contrast}.
Bigger text makes pages longer, so change only what the problems need.
Keep the warm, muted look: `heading` stays bronze, `dim` stays a quiet violet grey.
{feedback}Reply with the complete new theme as JSON only, with the same keys."""
PANEL = "#13111b"


def ui_signals(found: Inspection) -> list[Signal]:
    """What is left once the theme is as good as it gets."""
    text = {
        "small_text": ("Some text is too small to read", 6),
        "low_contrast": ("Some text is too faint to read", 7),
        "small_targets": ("Some controls are too small to tap", 7),
        "unlabelled": ("Some controls can't be used by keyboard or screen reader", 6),
        "overflow": ("Part of the page runs off the side of the screen", 8),
        "errors": ("The page has script errors", 9),
        "slow": ("The page is slow to come alive", 7),
    }
    counts = found.counts()
    out = []
    for kind, (title, weight) in text.items():
        n = sum(c[kind] for c in counts.values())
        if n:
            where = ", ".join(f"{s} {c[kind]}" for s, c in counts.items() if c[kind])
            out.append(
                Signal(
                    f"ui-{kind}",
                    title,
                    "Measured in the real dashboard, and changing sizes or colours can't fix it.",
                    [f"{n} places ({where})", *found.examples(kind)],
                    "the UI inspector finds none",
                    weight,
                    ["index.html"],
                )
            )
    longest = max(
        (
            (v.screens, f"{name} on {s}")
            for s, z in found.sizes.items()
            for name, v in z.views.items()
        ),
        default=(0.0, ""),
    )
    if longest[0] > 8:
        out.append(
            Signal(
                "ui-long-pages",
                "Some views take a lot of scrolling",
                "What matters is buried under detail.",
                [f"{longest[1]} is {longest[0]:.0f} screens long"],
                "no view is longer than 8 screens",
                5,
                ["index.html"],
            )
        )
    return out


def legible(t: theme.Theme) -> theme.Theme:
    """The smallest change to a theme that meets every limit: arithmetic, so no model needed."""

    def lighter(colour: str) -> str:
        rgb = [int(colour[i : i + 2], 16) for i in (1, 3, 5)]
        while contrast(colour, PANEL) < 4.6:
            rgb = [min(255, round(c * 1.04) + 1) for c in rgb]
            colour = "#" + "".join(f"{c:02x}" for c in rgb)
        return colour

    small = max(t.small_px, 12)
    return t.model_copy(
        update={
            "small_px": small,
            "text_px": max(t.text_px, small),
            "tap_px": max(t.tap_px, 44),
            **{k: lighter(getattr(t, k)) for k in ("text", "dim", "heading")},
        }
    )


@dataclass
class UiTeam:
    store: Store
    log: EventLog
    client: ModelClient
    ui_dir: Path
    inspect: Callable[[bool], Inspection]  # candidate? -> what was measured
    model: str = SMART_MODEL
    page: Path = Path(__file__).with_name("dashboard") / "static" / "index.html"
    label: str = "checking how easy the dashboard is to use"

    def _page_id(self) -> str:
        return hashlib.sha256(self.page.read_bytes()).hexdigest()[:12]

    def due(self, now: float, idle_since: float) -> bool:
        last = json.loads(self.store.kv_get(LAST_KEY) or "{}")
        fresh = now - float(last.get("ts", 0)) < EVERY_S
        return not fresh or last.get("page") != self._page_id()

    def trial(self, now: float) -> str:
        self.store.kv_set(LAST_KEY, json.dumps({"ts": now, "page": self._page_id()}))
        found = self.inspect(False)
        started = found.total()
        if any(c[k] for c in found.counts().values() for k in THEME_FIXES):
            found = self._tune(found)
        self.store.kv_set(
            LATEST_KEY, json.dumps({"ts": self.store.clock(), "counts": found.counts()})
        )
        signals = ui_signals(found)
        proposals.report(self.store, "ui", signals)
        self.log.emit(
            "ui.reviewed",
            agent=Role.UI_DESIGNER.value,
            before=started,
            after=found.total(),
            problems=[s.key for s in signals],
        )
        return f"checked the dashboard: {started} problems, {found.total()} left"

    def _tune(self, now: Inspection) -> Inspection:
        """Up to TRIES themes, each measured in the real page. One that measures better is used
        at once, and the next builds on it, until nothing is left that a theme can fix."""
        current, start = theme.load(self.ui_dir), now
        feedback = ""
        for n in range(1, TRIES + 1):
            if not any(c[k] for c in now.counts().values() for k in THEME_FIXES):
                break
            try:
                cand = legible(current)
                if n > 1 or cand == current:
                    text = self._ask(now, current, feedback)
                    text = text[text.find("{") : text.rfind("}") + 1]
                    cand = theme.Theme.model_validate_json(text)
            except ValidationError as exc:
                e = exc.errors()[0]
                feedback = f"Your last theme was invalid: {e['loc']} {e['msg']}. Fix that.\n"
                self._note(False, f"try {n} was not a valid theme")
                continue
            path = self._write("candidate", cand)
            got = self.inspect(True)
            lost = worse(now, got, start)
            if not lost and got.total() < now.total():
                path.replace(self.ui_dir / "theme.json")
                self._note(True, f"{now.total()} problems down to {got.total()}")
                now, current = got, cand
                feedback = "Your last theme helped and is in use. Now fix what is left.\n"
                continue
            why = "; ".join(lost[:4]) or f"{got.total()} problems, no fewer than now"
            self._note(False, why)
            tried = cand.model_dump_json()
            feedback = f"The theme {tried} was measured and refused: {why}.\n"
        return now

    def _ask(self, found: Inspection, current: theme.Theme, feedback: str) -> str:
        problems = []
        for kind in THEME_FIXES:
            n = sum(c[kind] for c in found.counts().values())
            if n:
                problems.append(f"- {kind}: {n}, such as {'; '.join(found.examples(kind, 4))}")
        prompt = _DESIGNER.format(
            problems="\n".join(problems),
            now=current.model_dump_json(),
            panel=PANEL,
            contrast=", ".join(
                f"{k} {contrast(getattr(current, k), PANEL):.1f}"
                for k in ("text", "dim", "heading")
            ),
            feedback=feedback,
        )
        msgs: list[ChatMessage] = [{"role": "user", "content": prompt}]
        out = acting(self.client, Role.UI_DESIGNER).chat(
            self.model, msgs, max_tokens=400, temperature=0.4
        )
        self.log.emit(
            "model.call",
            agent=Role.UI_DESIGNER.value,
            model=self.model,
            latency_ms=out.latency_ms,
            tokens_in=out.tokens_in,
            tokens_out=out.tokens_out,
        )
        return strip_thinking(out.text)

    def _write(self, name: str, t: theme.Theme) -> Path:
        self.ui_dir.mkdir(parents=True, exist_ok=True)
        path = check_path(Role.UI_DESIGNER, self.ui_dir, f"{name}.json", write=True)
        path.write_text(t.model_dump_json(indent=1), encoding="utf-8")
        return path

    def _note(self, adopted: bool, text: str) -> None:
        changes = json.loads(self.store.kv_get(CHANGES_KEY) or "[]")
        entry = {"ts": self.store.clock(), "adopted": adopted, "text": text}
        self.store.kv_set(CHANGES_KEY, json.dumps([entry, *changes][:8]))
        self.log.emit("ui.theme", agent=Role.UI_DESIGNER.value, adopted=adopted, reason=text[:300])


def summary(store: Store) -> dict[str, Any] | None:
    raw = store.kv_get(LATEST_KEY)
    if not raw:
        return None
    return {**json.loads(raw), "changes": json.loads(store.kv_get(CHANGES_KEY) or "[]")}
