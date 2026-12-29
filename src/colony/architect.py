"""The architecture review: once a day while idle, a critical look at all of Colony.

Three sources, all measured by code: how work flows (the event log), what was found but
never acted on (the experiments), and the shape of the code itself. Whatever crosses a
limit becomes a proposal on the board (`proposals`). For the worst few, a researcher looks up
how others solve such a problem and a local model drafts a design. The model never decides what
is wrong: asked for a judgement it approves nearly everything.

The review belongs to the efficiency agent (system tier). It writes no code: accepted
proposals are built in a PR.
"""

from __future__ import annotations

import ast
import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from colony import page, proposals
from colony.logs import Event, EventLog, read_since
from colony.models import SMART_MODEL, ModelClient
from colony.proposals import Proposal, Signal
from colony.research import Findings
from colony.schemas import Message, Role
from colony.store import Store
from colony.studio.desk import Desk, form
from colony.studio.desk import text as short

EVERY_S = 24 * 3600.0
WINDOW_S = 48 * 3600.0
DESIGNS_PER_REVIEW = 4  # model calls are the only cost
LAST_KEY = "architect:last"

NOISE_SHARE = 0.4
REJECTED_SHARE = 0.4
SAME_SCORE_SHARE = 0.5
NO_GAIN_SHARE = 0.6
REPEATS = 10
STANDING_ALERTS = 6
BIG_MODULE = 600  # lines
LONG_FUNCTION = 90
LAYER_BREAKS = 3


def _pct(part: int, whole: int) -> str:
    return f"{part / whole:.0%} ({part} of {whole})"


# --- how work flows ---------------------------------------------------------------------------


def flow_signals(events: list[Event]) -> list[Signal]:
    out: list[Signal] = []
    by = Counter(str(e.get("event")) for e in events)

    if len(events) >= 500:
        name, n = by.most_common(1)[0]
        if n / len(events) > NOISE_SHARE:
            out.append(
                Signal(
                    "log-noise",
                    f"One kind of event fills the log: {name}",
                    f"Agents judge recent work by reading the end of the log, and {name} "
                    "pushes the useful events out of what they can see.",
                    [f"{name} is {_pct(n, len(events))} of all events"],
                    f"no event is more than {NOISE_SHARE:.0%} of the log",
                    8,
                    ["squad.py", "logs.py", "health.py"],
                )
            )

    proposed, rejected = by["plan.proposed"], by["plan.rejected"]
    if proposed >= 10 and rejected / proposed > REJECTED_SHARE:
        why = Counter(
            (str(e.get("slot")), str(e.get("reason", "")).split(":")[0][:80])
            for e in events
            if e.get("event") == "plan.rejected"
        )
        out.append(
            Signal(
                "wasted-proposals",
                "Too many art drafts break the rules",
                "The worker is told every rule, so the form or the instructions are at fault.",
                [f"rejected: {_pct(rejected, proposed)}"]
                + [f"{slot}: {reason} ({n}x)" for (slot, reason), n in why.most_common(3)],
                f"under {REJECTED_SHARE:.0%} of drafts rejected over two days",
                7,
                ["art_forms.py", "art_gate.py"],
            )
        )

    scores = Counter(str(e.get("score")) for e in events if e.get("event") == "plan.reviewed")
    reviews = sum(scores.values())
    if reviews >= 10:
        same, n = scores.most_common(1)[0]
        if n / reviews > SAME_SCORE_SHARE:
            out.append(
                Signal(
                    "reviewer-cannot-tell",
                    "The reviewer gives nearly everything the same score",
                    "A review that never tells candidates apart costs a call and decides nothing.",
                    [f"scored '{same}': {_pct(n, reviews)}"],
                    f"no single score in more than {SAME_SCORE_SHARE:.0%} of reviews",
                    8,
                    ["art_direction.py", "art_picture.py"],
                )
            )

    ends = [e for e in events if e.get("event") == "improve.finished"]
    empty = sum(1 for e in ends if not any((e.get("adopted") or {}).values()))
    if len(ends) >= 3 and empty / len(ends) > NO_GAIN_SHARE:
        out.append(
            Signal(
                "runs-without-gain",
                "Most improvement runs change nothing",
                "The loop spends GPU time on work that no longer gets better.",
                [f"runs that adopted nothing: {_pct(empty, len(ends))}"],
                f"under {NO_GAIN_SHARE:.0%} of runs end with nothing adopted",
                7,
                ["improve.py", "planner.py"],
            )
        )

    errors = Counter(
        (str(e["event"]), str(e.get("error", ""))[:120])
        for e in events
        if e.get("level") == "error"
    )
    for (name, text), n in errors.most_common(2):
        if n >= REPEATS:
            out.append(
                Signal(
                    f"repeated-error-{name}",
                    f"The same failure keeps repeating: {name}",
                    "Something retries without learning that it can't work.",
                    [f"{n} times in two days: {text}"],
                    f"the same error fewer than {REPEATS} times in two days",
                    9,
                    ["improve.py", "health.py", "worker.py"],
                )
            )
    return out


def finding_signals(findings: list[dict[str, Any]]) -> list[Signal]:
    """Experiments that found something better which nobody applied."""
    if not findings:
        return []
    return [
        Signal(
            "unused-findings",
            "Faster settings were found but never applied",
            "Experiments cost hours of GPU time and only pay off if their results are used. "
            "The optimizer confirms each on more jobs by itself; a confirmed one is ready to "
            "be applied.",
            [
                f"{'confirmed' if f.get('confirmed') else 'not confirmed yet'}: "
                f"{f.get('setting')}: {f.get('why')}"
                for f in findings[:3]
            ],
            "every finding is confirmed on at least ten jobs, then applied or dropped",
            8,
            ["optimize.py", "worker.py"],
        )
    ]


def note_signals(notes: list[Message]) -> list[Signal]:
    """What agents told the system tier: failures no lesson can fix, and alerts that stay on."""
    out: list[Signal] = []
    alerts: Counter[str] = Counter()
    text: dict[str, str] = {}
    for m in notes:
        if m.body.get("needs_system_change"):
            sig = str(m.body.get("signature"))
            out.append(
                Signal(
                    f"escalated-{sig}"[:80],
                    f"Agents can't get past: {sig}",
                    "The resolver found no rule that would prevent this failure.",
                    [f"seen {m.body.get('seen')} times"]
                    + [str(x)[-200:] for x in m.body.get("examples", [])[-2:]],
                    "it no longer comes up",
                    9,
                    ["resolver.py", "pipeline.py", "sandbox.py"],
                )
            )
        elif m.body.get("rule"):
            alerts[str(m.body["rule"])] += 1
            text[str(m.body["rule"])] = str(m.body.get("text", ""))
    for rule, n in alerts.most_common(3):
        if n >= STANDING_ALERTS:
            out.append(
                Signal(
                    f"standing-alert-{rule}"[:80],
                    f"The efficiency agent keeps raising the same alert: {rule}",
                    "Management is told each time, and it has not gone away.",
                    [f"{n} times in two days, last: {text[rule]}"],
                    f"raised fewer than {STANDING_ALERTS} times in two days",
                    7,
                    ["efficiency.py", "planner.py", "worker.py"],
                )
            )
    return list({s.key: s for s in out}.values())


# --- the code ---------------------------------------------------------------------------------


def _imports(tree: ast.Module) -> set[str]:
    """Colony modules imported at the top of the file, as dotted names without `colony.`"""
    out: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("colony"):
            base = node.module.removeprefix("colony").strip(".")
            out |= {base} if base else {a.name for a in node.names}
    return out


def code_signals(src: Path) -> list[Signal]:
    big: list[tuple[int, str]] = []
    long: list[tuple[int, str]] = []
    upward: list[str] = []
    modules: set[str] = set()
    for path in sorted(src.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        lines = text.count("\n")
        if lines > BIG_MODULE:
            big.append((lines, path.name))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.end_lineno:
                size = node.end_lineno - node.lineno
                if size > LONG_FUNCTION:
                    long.append((size, f"{path.name}: {node.name}()"))
                    modules.add(path.name)
        if path.parent == src and path.name not in ("api.py", "__main__.py"):
            used = sorted(m for m in _imports(tree) if m.startswith("dashboard"))
            if used:
                upward.append(f"{path.name} imports {', '.join(used)}")
    out = []
    if big or long:
        big.sort(reverse=True)
        long.sort(reverse=True)
        out.append(
            Signal(
                "oversized-code",
                "Some modules and functions do too much",
                "Big units are where changes break things, and too long for a local model to read.",
                [f"{name}: {n} lines" for n, name in big[:4]]
                + [f"{name}: {n} lines" for n, name in long[:5]],
                f"no module over {BIG_MODULE} lines and no function over {LONG_FUNCTION}",
                5,
                sorted({name for _, name in big} | modules),
            )
        )
    if len(upward) >= LAYER_BREAKS:
        out.append(
            Signal(
                "core-depends-on-dashboard",
                "The core depends on the dashboard",
                "Agents reach into the display code for basics such as reading the log, so a "
                "change to the interface can break them.",
                upward,
                f"fewer than {LAYER_BREAKS} core modules import the dashboard",
                6,
                [u.split()[0] for u in upward] + ["scene.py", "logs.py"],
            )
        )
    return out


def outline(src: Path, names: list[str], limit: int = 2600) -> str:
    """What the named modules are and which functions they have: enough to design against."""
    parts = []
    for path in sorted(src.rglob("*.py")):
        if path.name not in names:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        text = f"{path.name}: {(ast.get_docstring(tree) or '').split(chr(10) * 2)[0]}\n"
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                text += f"  {node.name}({', '.join(a.arg for a in node.args.args)})\n"
            elif isinstance(node, ast.ClassDef):
                methods = [m.name for m in node.body if isinstance(m, ast.FunctionDef)]
                text += f"  class {node.name}: {', '.join(methods)}\n"
        parts.append(text[:limit])
    parts += [page.outline(src / page.STATIC / n) for n in page.FLOOR if n in names]
    return "\n".join(parts)


_ASK = """A measurement of a Python app that runs local AI models found this problem:
{problem}
{evidence}

A researcher can look up one question for you in Wikipedia, the Python docs, GitHub and PyPI.
What general technique, library or known practice would help to fix it? Ask it as one short
question that makes sense to someone who has never seen this app: no file names, function names or
numbers of ours. Give "" if only this app's own code can tell."""


def question_for(desk: Desk, p: Proposal, src: Path) -> str:
    """What to look up for this problem, or "". The researcher sends words of it to websites, so
    one that names anything of Colony's isn't asked."""
    prompt = _ASK.format(problem=p.problem, evidence="\n".join(p.evidence)[:1500])
    reply = desk.ask(Role.EFFICIENCY.value, prompt, form({"question": short(200)}), 200) or {}
    asked = str(reply.get("question", "")).strip()
    ours = {"colony", *(f.stem for f in src.rglob("*.py") if "_" in f.stem)}
    said = asked.lower()
    return "" if ".py" in said or "_" in said or any(o in said for o in ours) else asked


# --- the review -------------------------------------------------------------------------------


@dataclass
class Architect:
    store: Store
    log: EventLog
    client: ModelClient
    src: Path
    findings: Callable[[], list[dict[str, Any]]]
    research: Callable[[str], Findings] | None = None  # look a question up on the web
    model: str = SMART_MODEL
    label: str = "reviewing Colony's architecture"

    def due(self, now: float, idle_since: float) -> bool:
        return now - float(self.store.kv_get(LAST_KEY) or 0) >= EVERY_S

    def signals(self, now: float) -> list[Signal]:
        return [
            *flow_signals(read_since(self.log.path, now - WINDOW_S)),
            *finding_signals(self.findings()),
            *note_signals(self.store.inbox(Role.LOG_REVIEWER, now - WINDOW_S, limit=1000)),
            *code_signals(self.src),
        ]

    def _look_up(self, p: Proposal) -> list[tuple[str, str]]:
        """What the web says that may help, each point with its page. A design can do without."""
        if self.research is None:
            return []
        desk = Desk(self.client, self.log, "You review software design.", self.model)
        try:
            if not (asked := question_for(desk, p, self.src)):
                return []
            return self.research(asked).sourced()
        except Exception as e:  # the web is out of our hands
            self.log.emit("research.failed", level="warn", agent="researcher", error=repr(e)[:300])
            return []

    def trial(self, now: float) -> str:
        self.store.kv_set(LAST_KEY, json.dumps(now))
        found = self.signals(now)
        designed = self.designs(proposals.report(self.store, "architecture", found))
        self.log.emit(
            "architect.reviewed",
            agent=Role.EFFICIENCY.value,
            problems=[s.key for s in found],
            designed=designed,
        )
        return f"reviewed the architecture: {len(found)} problems, {designed} new designs"

    def designs(self, todo: list[Proposal]) -> int:
        """Drafts one for the worst few, and says how many."""
        designed = 0
        for p in todo[:DESIGNS_PER_REVIEW]:
            design = proposals.draft(
                self.client,
                self.log,
                p,
                role=Role.EFFICIENCY,
                model=self.model,
                outline=outline(self.src, p.modules),
                notes=self._look_up(p),
            )
            if design:
                proposals.set_design(self.store, p.key, design)
                designed += 1
        return designed
