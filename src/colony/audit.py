"""The audit team: once a day while idle, five auditors check that Colony is sound.

    timing       is the log whole and in order, does everything that starts also end?
    efficiency   where does the models' time go, and did anyone get slower than they were?
    upkeep       code nobody uses, code that is there twice, files that keep growing
    building     what does the builder fail at, when someone asked for a change?
    security     can another website or device get in, does a secret show, is code run unchecked?

Each measures, in code, and only reads. What crosses a limit goes on the board (`proposals`) with
its numbers, a local model drafts a fix, and the `builder` builds it: whoever finds a problem isn't
who fixes it. A problem that is gone at the next audit closes itself. Every audit is kept, so the
next one has something to compare with. The architecture review (`architect`) looks at how good the
work and the design are; this looks at whether the machine runs as it should.
"""

from __future__ import annotations

import ast
import json
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import Any

import httpx

from colony import proposals
from colony.logs import MAX_BYTES, Event, EventLog, read_since
from colony.policy import check_inspect_url
from colony.proposals import Proposal, Signal
from colony.rewrite import kind
from colony.schemas import Role
from colony.store import Store

EVERY_S = 24 * 3600.0
WINDOW_S = 24 * 3600.0
LAST_KEY, HISTORY_KEY = "audit:last", "audit:history"
KEPT = 30  # audits

DISORDER_S = 0.5  # lines a few ms apart may swap
UNPAIRED = 0.1  # share of calls: a restart cuts some off
LOADING = 0.2  # share of the models' time
CUT_OFF = 0.1  # share of an agent's replies
SLOWER = 1.6  # times what it used to take
ENOUGH = 20  # calls, before an agent is judged
_GIVEN_UP = "setback given up"
BEFORE = 3  # audits, before one is compared with them
ANSWERED_S = 3600.0
READ_S = 1.0  # to read a day of the log
GREW_MB = 200.0  # since the last audit
SAME_LINES = 5  # shorter functions may look alike


@dataclass
class Found:
    """What one auditor looked at, and what is wrong."""

    looked_at: str
    signals: list[Signal] = field(default_factory=list)
    numbers: dict[str, float] = field(default_factory=dict)  # for the next audit


# --- timing -----------------------------------------------------------------------------------


def timing(events: list[Event], now: float) -> Found:
    if not events:
        raise ValueError("there is no log of the last day")
    out = Found(f"{len(events)} log entries")
    late = [
        f"{b.get('event')} by {b.get('agent')} is {a['ts'] - b['ts']:.1f} s earlier than the line "
        "before it"
        for a, b in pairwise(events)
        if a["ts"] - b["ts"] > DISORDER_S
    ]
    broken = sum(e.get("event") == "log.malformed" for e in events)
    if late or broken:
        evidence = [f"{len(late)} lines out of order", f"{broken} damaged lines", *late[:3]]
        out.signals.append(
            Signal(
                "audit-timing-log", "The log isn't whole or not in order",
                "Every agent judges recent work by the log, so it has to be right.",
                evidence, "no damaged lines, and none more than half a second out of order", 8,
                ["logs.py"],
            )
        )  # fmt: skip

    begun = max((e["ts"] for e in events if e.get("event") == "control_plane.started"), default=0)
    ran = [e for e in events if e["ts"] >= begun]  # by the code as it is now
    starts = Counter(str(e.get("agent")) for e in ran if e.get("event") == "model.started")
    ends = Counter(str(e.get("agent")) for e in ran if e.get("event") == "model.call")
    odd = [
        f"{a}: {starts[a]} calls started, {ends[a]} ended"
        for a in sorted(starts | ends)
        if (most := max(starts[a], ends[a])) >= ENOUGH
        and abs(starts[a] - ends[a]) / most > UNPAIRED
    ]
    if odd:
        out.signals.append(
            Signal(
                "audit-timing-pairs", "Model calls that start and never end, or the reverse",
                "The dashboard shows an agent at work from the start of a call to its end.",
                odd, f"starts and ends differ by less than {UNPAIRED:.0%} for every agent", 6,
                ["coding.py", "studio/desk.py"],
            )
        )  # fmt: skip

    ended = {
        e.get("task_id")
        for e in events
        if e.get("event") in ("request.answered", "request.error", "request.stopped")
    }
    lost = [
        str(e.get("request"))[:100]
        for e in events
        if e.get("event") == "request.received"
        and e.get("task_id") not in ended
        and now - e["ts"] > ANSWERED_S
    ]
    if lost:
        out.signals.append(
            Signal(
                "audit-timing-lost", "Requests that nobody answered",
                "Someone asked, and got neither an answer nor a reason.",
                [f"{len(lost)} after more than an hour", *lost[:3]],
                "every request is answered, stopped or failed with a reason", 10,
                ["frontdesk.py", "store.py"],
            )
        )  # fmt: skip
    return out


# --- efficiency -------------------------------------------------------------------------------


def efficiency(events: list[Event], before: list[dict[str, float]]) -> Found:
    """`before`: the numbers of earlier audits, the latest last."""
    calls = [e for e in events if e.get("event") == "model.call"]
    out = Found(f"{len(calls)} model calls")
    total = sum(float(c.get("latency_ms") or 0) for c in calls)
    loads: Counter[str] = Counter()
    worked: dict[str, list[float]] = defaultdict(list)
    cut: Counter[str] = Counter()
    for c in calls:
        who = f"{c.get('agent')} on {c.get('model')}"
        load = float(c.get("load_ms") or 0)
        loads[who] += round(load / 1000)
        worked[who].append((float(c.get("latency_ms") or 0) - load) / 1000)
        cut[who] += bool(c.get("truncated"))

    if len(calls) >= ENOUGH and (share := loads.total() * 1000 / total if total else 0) > LOADING:
        out.signals.append(
            Signal(
                "audit-efficiency-loading", "The models spend too long being loaded",
                "The large ones don't fit on the card together, so each change costs 25 seconds.",
                [f"{share:.0%} of {total / 3.6e6:.1f} h went on loading"]
                + [f"{who}: {s} s" for who, s in loads.most_common(4)],
                f"under {LOADING:.0%} of the models' time", 8, ["turns.py", "coach.py"],
            )
        )  # fmt: skip

    slower, wordy = [], []
    for who, took in sorted(worked.items()):
        if len(took) < ENOUGH:
            continue
        now_s = out.numbers[who] = round(median(took), 2)
        then = [b[who] for b in before if who in b][-7:]
        if len(then) >= BEFORE and now_s > max(median(then) * SLOWER, 1.0):
            slower.append(f"{who}: {now_s:.1f} s a call, used to be {median(then):.1f} s")
        if cut[who] / len(took) > CUT_OFF:
            wordy.append(f"{who}: {cut[who]} of {len(took)} replies")
    if slower:
        out.signals.append(
            Signal(
                "audit-efficiency-slower", "Some agents got slower",
                "They take longer for the same kind of call than in earlier audits.",
                slower, f"no agent takes {SLOWER} times as long as it used to", 6, ["models.py"],
            )
        )  # fmt: skip
    if wordy:
        out.signals.append(
            Signal(
                "audit-efficiency-cut-off", "Replies are cut off by the limit on their length",
                "A reply that is cut off is thrown away and asked for again.",
                wordy, f"under {CUT_OFF:.0%} of any agent's replies", 6, ["studio/desk.py"],
            )
        )  # fmt: skip
    return out


# --- building ---------------------------------------------------------------------------------


def building(events: list[Event], before: list[dict[str, float]]) -> Found:
    """Which mistakes keep it from building what was asked for. They are kept with each audit:
    one bad day says little, and the same mistake for a week is a weakness of Colony's."""
    wishes = [e for e in events if str(e.get("key")).startswith("asked-")]
    drafts = [e for e in wishes if e.get("event") == "builder.sent_back"]
    out = Found(f"{len(drafts)} drafts sent back")
    today = Counter(f"setback {kind(str(e.get('why')))}"[:200] for e in drafts)
    today[_GIVEN_UP] = sum(e.get("event") == "builder.gave_up" for e in wishes)
    out.numbers = {k: float(n) for k, n in today.items() if n}
    week = Counter[str]()
    for numbers in [*before[-6:], out.numbers]:
        week.update({k: int(n) for k, n in numbers.items() if k.startswith("setback ")})
    if gave_up := week.pop(_GIVEN_UP, 0):
        out.signals.append(
            Signal(
                "audit-building-wishes", "Colony fails at building what it was asked for",
                "Someone asked for a change, and every draft was sent back.",
                [f"given up {gave_up} times in the last 7 audits"]
                + [f"{n} drafts: {k.removeprefix('setback ')}" for k, n in week.most_common(5)],
                "no request is given up", 7, ["asked.py"],
            )
        )  # fmt: skip
    return out


# --- upkeep -----------------------------------------------------------------------------------

_WORD = re.compile(r"\w+")


class _Shape(ast.NodeTransformer):
    """The same names for the same roles, so that a copy with other names is still a copy."""

    def __init__(self) -> None:
        self.names: dict[str, str] = {}

    def visit_Name(self, node: ast.Name) -> ast.Name:
        node.id = self.names.setdefault(node.id, f"v{len(self.names)}")
        return node

    def visit_arg(self, node: ast.arg) -> ast.arg:
        node.arg = self.names.setdefault(node.arg, f"v{len(self.names)}")
        node.annotation = None
        return node


def code(src: Path) -> Found:
    """`src` is the package. What only its tests use counts as unused; scripts do count."""
    texts = {p: p.read_text("utf-8") for p in sorted(src.rglob("*.py"))}
    words = Counter(w for t in texts.values() for w in _WORD.findall(t))
    for more in ("scripts", "projects"):
        for p in (src.parents[1] / more).rglob("*.py"):
            words.update(_WORD.findall(p.read_text("utf-8")))
    unused: list[tuple[str, str]] = []
    shapes: dict[str, list[tuple[str, str]]] = defaultdict(list)
    n = 0
    for path, said in texts.items():
        tree = ast.parse(said)
        # a method may be there for the library whose class it extends
        theirs = {
            id(f) for c in ast.walk(tree) if isinstance(c, ast.ClassDef) and c.bases for f in c.body
        } | {
            id(f)
            for c in ast.walk(tree)
            if isinstance(c, ast.ClassDef)
            for f in c.body
            if isinstance(f, ast.AsyncFunctionDef)
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                continue
            n += 1
            where = path.name, f"{path.name}:{node.lineno} {node.name}"
            used = words[node.name] > 1 or node.decorator_list or id(node) in theirs
            if not used and not node.name.startswith(("__", "visit_")):
                unused.append(where)
            if not isinstance(node, ast.ClassDef) and node.end_lineno:
                body = [s for s in node.body if not isinstance(s, ast.Expr | ast.Pass)]
                if body and node.end_lineno - body[0].lineno >= SAME_LINES - 1:
                    shape = _Shape()
                    for a in node.args.args:
                        shape.names.setdefault(a.arg, f"v{len(shape.names)}")
                    copy = ast.parse("\n".join(ast.unparse(s) for s in node.body))
                    shapes[ast.dump(shape.visit(copy))].append(where)
    out = Found(f"{n} functions and classes")
    twice = [w for w in shapes.values() if len(w) > 1]
    if unused:
        out.signals.append(
            Signal(
                "audit-upkeep-unused", "Code that nothing uses",
                "It has to be read, tested and kept working for nothing.",
                [name for _, name in unused[:8]], "nothing is defined that only its tests use", 5,
                sorted({m for m, _ in unused}),
            )
        )  # fmt: skip
    if twice:
        out.signals.append(
            Signal(
                "audit-upkeep-twice", "The same code in two places",
                "A mistake fixed in one stays in the other.",
                [" = ".join(name for _, name in w) for w in twice[:6]],
                f"no two functions of {SAME_LINES} lines or more do the same steps", 5,
                sorted({m for w in twice for m, _ in w}),
            )
        )  # fmt: skip
    return out


def growth(home: Path, log: Path, now: float, before: list[dict[str, float]]) -> Found:
    began = time.perf_counter()
    read_since(log, now - WINDOW_S)
    took = time.perf_counter() - began
    out = Found("its own files")
    for path in sorted(home.iterdir()) if home.is_dir() else []:
        files = path.rglob("*") if path.is_dir() else [path]
        size = sum(f.stat().st_size for f in files if f.is_file()) / 1e6
        if size >= 1:
            out.numbers[f"MB {path.name}"] = round(size, 1)
    last = before[-1] if before else {}
    grew = [
        f"{k[3:]}: {last[k]:.0f} MB, now {v:.0f} MB"
        for k, v in out.numbers.items()
        if k in last and v - last[k] > GREW_MB
    ]
    if grew:
        out.signals.append(
            Signal(
                "audit-upkeep-growth", "Files that grow without end",
                "Colony runs for months, so whatever is only ever added to fills the disk.",
                grew, f"nothing grows by more than {GREW_MB:.0f} MB between two audits", 6,
                ["up.py", "logs.py", "sandbox.py"],
            )
        )  # fmt: skip
    if took > READ_S:
        out.signals.append(
            Signal(
                "audit-upkeep-reading", "Reading the log takes too long",
                "Several agents read it every minute.",
                [f"one day of it: {took:.1f} s"], f"under {READ_S:.0f} s for a day", 7,
                ["logs.py"],
            )
        )  # fmt: skip
    return out


# --- security ---------------------------------------------------------------------------------

_ELSEWHERE = "https://another-site.example"
# asked for, as whom, and what has to come back. Each does no harm if it does get through
PROBES: tuple[tuple[str, str, str, dict[str, str], int], ...] = (
    ("another website presses a button", "POST", "/dashboard/inspection?run=audit",
     {"Origin": _ELSEWHERE, "Sec-Fetch-Site": "cross-site"}, 403),
    ("a website that says it is this PC reads along", "GET", "/dashboard/scene",
     {"Host": "another-site.example"}, 403),
    ("another device without the token", "GET", "/dashboard/scene",
     {"X-Forwarded-For": "203.0.113.9"}, 401),
)  # fmt: skip
_RUNS = {"eval", "exec", "os.system", "os.popen", "pickle.load", "pickle.loads", "marshal.loads"}
FENCED = {("jail.py", "exec")}  # the sandbox itself, once it has locked itself in


def _unchecked(src: Path) -> list[tuple[str, str]]:
    out = []
    for path in sorted(src.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = ast.unparse(node.func)
            what = [name] if name in _RUNS and (path.name, name) not in FENCED else []
            for k in node.keywords:
                value = k.value.value if isinstance(k.value, ast.Constant) else None
                if (k.arg, value) in (("shell", True), ("verify", False)):
                    what.append(f"{name}({k.arg}={value!r})")
            out += [(path.name, f"{path.name}:{node.lineno} {w}") for w in what]
    return out


def _shown(home: Path) -> list[str]:
    """Logs with the access token in them. The token itself is never repeated."""
    kept = home / "remote_token"
    token = kept.read_bytes().strip() if kept.exists() else b""
    if not token:
        return []
    out = []
    for path in sorted((home / "logs").glob("*")):
        if path.is_file():
            with path.open("rb") as f:
                f.seek(max(0, path.stat().st_size - MAX_BYTES))
                if f.read().find(token) >= 0:
                    out.append(f"the access token is in {path.name}")
    return out


def security(home: Path, src: Path, root: str, transport: httpx.BaseTransport | None) -> Found:
    """`root`: Colony's address on this PC. Raises when it doesn't answer: a door that
    wasn't tried isn't shut."""
    check_inspect_url(Role.AUDITOR, f"{root}/dashboard")
    open_doors = []
    with httpx.Client(timeout=10, transport=transport, trust_env=False) as web:
        web.get(f"{root}/dashboard").raise_for_status()
        for who, method, path, headers, expected in PROBES:
            got = web.request(method, root + path, headers=headers).status_code
            if got != expected:
                open_doors.append(f"{who}: answered {got}, not {expected}")
    out = Found(f"{len(PROBES)} ways in, all code and logs")
    if open_doors:
        out.signals.append(
            Signal(
                "audit-security-door", "Someone else can reach Colony",
                "Whoever gets in can read the chats, pause the work and give it orders.",
                open_doors, "every one of these is refused", 10, ["remote.py", "api.py"],
            )
        )  # fmt: skip
    if shown := _shown(home):
        out.signals.append(
            Signal(
                "audit-security-secret", "The access token shows up in a log",
                "Agents read the logs, and logs get copied. A token there opens the dashboard.",
                shown, "no log has the token in it", 9, ["remote.py", "api.py", "__main__.py"],
            )
        )  # fmt: skip
    if unchecked := _unchecked(src):
        out.signals.append(
            Signal(
                "audit-security-code", "Code or commands are run without a check",
                "What an agent or a website wrote must never get there.",
                [what for _, what in unchecked[:6]],
                "only the sandbox runs code that was made up on the way", 9,
                sorted({m for m, _ in unchecked}),
            )
        )  # fmt: skip
    return out


# --- the team ---------------------------------------------------------------------------------


@dataclass
class AuditTeam:
    store: Store
    log: EventLog
    home: Path
    src: Path
    root: str  # its address on this PC
    draft: Callable[[list[Proposal]], int] = lambda _: 0  # designs for new problems
    transport: httpx.BaseTransport | None = None
    label: str = "auditing Colony"

    def due(self, now: float, idle_since: float) -> bool:
        return now - float(self.store.kv_get(LAST_KEY) or 0) >= EVERY_S

    def _auditors(self, now: float, before: list[dict[str, float]]) -> dict[str, list[Any]]:
        ours = read_since(self.log.path, now - WINDOW_S)
        tests = read_since(self.home / "evals" / "events.jsonl", now - WINDOW_S)
        return {
            "timing": [lambda: timing(ours, now)],
            "efficiency": [lambda: efficiency([*ours, *tests], before)],
            "building": [lambda: building(ours, before)],
            "upkeep": [
                lambda: code(self.src),
                lambda: growth(self.home, self.log.path, now, before),
            ],
            "security": [lambda: security(self.home, self.src, self.root, self.transport)],
        }

    def trial(self, now: float) -> str:
        self.store.kv_set(LAST_KEY, json.dumps(now))
        kept = history(self.store)
        signals: list[Signal] = []
        checks: dict[str, dict[str, Any]] = {}
        numbers: dict[str, float] = {}
        for name, parts in self._auditors(now, [a["numbers"] for a in kept]).items():
            try:
                found = [part() for part in parts]
            except Exception as e:  # it says so, and what it found before stays open
                self.log.emit(
                    "audit.failed", level="warn", agent="auditor", check=name, error=repr(e)[:300]
                )
                checks[name] = {"failed": repr(e)[:200], "found": []}
                signals += self._still_open(name)
                continue
            mine = [s for f in found for s in f.signals]
            signals += mine
            checks[name] = {
                "looked_at": ", ".join(f.looked_at for f in found),
                "found": [s.title for s in mine],
            }
            for f in found:
                numbers |= f.numbers
        kept.append({"ts": now, "checks": checks, "numbers": numbers})
        self.store.kv_set(HISTORY_KEY, json.dumps(kept[-KEPT:]))
        designed = self.draft(proposals.report(self.store, "audit", signals))
        self.log.emit(
            "audit.finished", agent="auditor", problems=[s.key for s in signals],
            failed=[n for n, c in checks.items() if "failed" in c], designed=designed,
        )  # fmt: skip
        return f"audited Colony: {len(signals)} problems"

    def _still_open(self, name: str) -> list[Signal]:
        known = [
            Proposal.model_validate_json(raw)
            for raw in self.store.kv_prefix(f"proposal:audit-{name}-").values()
        ]
        return [
            Signal(p.key, p.title, p.problem, p.evidence, p.measure, p.weight, p.modules)
            for p in known
            if not p.solved
        ]


def history(store: Store) -> list[dict[str, Any]]:
    """Every audit that was kept, the latest last."""
    return list(json.loads(store.kv_get(HISTORY_KEY) or "[]"))
