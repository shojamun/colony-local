"""The deep review: Claude reads Colony's code and history, and says what is really wrong.

The daily architecture review (`architect`) only finds what somebody thought to measure, and
a local model asked to judge code approves nearly everything. So the efficiency agent's
hardest work goes to a Claude session, which reads the code with its own tools and follows
docs/DEEP-REVIEW.md. This module is the two ends of that, both plain code:

* `brief`: the numbers to start from (what retries, triage and plans really achieve, where
  the time goes, what is on the board), so Claude's effort goes into thinking.
* `submit`: checks what comes back. A finding must quote code that is there, word for word,
  and rest on a number; one about a better model or tool cites the page it comes from instead.
  Otherwise the whole submission is refused, with every reason.

What passes goes on the board like any other proposal. The review changes no code.
"""

from __future__ import annotations

import ast
import re
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from typing import Any

from pydantic import BaseModel, Field, TypeAdapter, ValidationError, model_validator

from colony import optimize, proposals
from colony.budget import ClaudeBudget
from colony.logs import Event, EventLog, read_since
from colony.policy import Action, PolicyViolation, check_action, check_path
from colony.proposals import Design, Signal
from colony.schemas import Role
from colony.store import Store

WINDOW_S = 7 * 86400.0
MAX_FINDINGS = 8  # the few that matter, not a list of everything
MIN_QUOTE = 20  # characters: long enough to be found in one place only
PREFIX = "deep-"


class Quote(BaseModel):
    file: str  # relative to src/colony
    text: str = Field(min_length=MIN_QUOTE)


class Source(BaseModel):
    url: str = Field(pattern=r"^https://[^\s/]+\.[^\s]+$", max_length=300)
    says: str = Field(min_length=20, max_length=300)  # what it shows, in the reviewer's words


class Finding(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{3,50}$")
    title: str = Field(min_length=10, max_length=120)
    problem: str = Field(min_length=40, max_length=900)
    evidence: list[str] = Field(min_length=1, max_length=6)
    code: list[Quote] = Field(default=[], max_length=5)
    sources: list[Source] = Field(default=[], max_length=5)  # for something new from outside
    measure: str = Field(min_length=10, max_length=300)
    weight: float = Field(ge=0, le=10)
    design: Design

    @model_validator(mode="after")
    def _rests_on_something(self) -> Finding:
        if not self.code and not self.sources:
            raise ValueError("quote the code it is about, or cite a source")
        return self


# --- what Claude starts from --------------------------------------------------------------------


def _share(part: float, whole: float) -> str:
    return f"{part:.0f} of {whole:.0f} ({part / whole:.0%})" if whole else "none"


def _process_event(
    e: Event,
    last: dict[Any, str],
    issues: dict[Any, int],
    after: Counter[tuple[str, str]],
    lint: Counter[bool],
    model: dict[Any, str],
    pending: dict[Any, str],
    triage: dict[str, list[tuple[bool, float]]],
) -> None:
    w, kind = e.get("worker"), e.get("event")
    if w is None:
        return
    if kind == "job.started":
        if pending.get(w) == "retry_bigger" and model.get(w) == e.get("model"):
            pending[w] = "retry_bigger, but on the same model"
        model[w] = str(e.get("model"))
        last.pop(w, None)
        issues.pop(w, None)
    elif kind == "manager.triage":
        if e.get("action") != "ask_user":  # that ends the job: the next one is another
            pending[w] = str(e.get("action"))
    elif kind == "job.finished" and w in pending:
        triage[pending.pop(w)].append(
            (e.get("stage") == "done", float(e.get("wall_ms", 0)) / 60000)
        )
    elif kind in ("test.run", "sandbox.rejected"):
        bad = kind == "sandbox.rejected" or e.get("failed") or e.get("errors")
        now = "refused" if kind == "sandbox.rejected" else "failed" if bad else "passed"
        if last.get(w) in ("refused", "failed"):
            after[(last[w], now)] += 1
        last[w] = now
    elif kind == "lint.run":
        n = int(e.get("issues", 0))
        if issues.get(w):
            lint[n < issues[w]] += 1
        issues[w] = n


def retries(events: list[Event]) -> list[str]:
    """What the next round achieved, by how the last one ended; and each kind of triage."""
    last: dict[Any, str] = {}
    issues: dict[Any, int] = {}
    after: Counter[tuple[str, str]] = Counter()
    lint: Counter[bool] = Counter()
    model: dict[Any, str] = {}
    pending: dict[Any, str] = {}
    triage: dict[str, list[tuple[bool, float]]] = defaultdict(list)
    for e in events:
        _process_event(e, last, issues, after, lint, model, pending, triage)
    out = []
    for was, label in (("failed", "failed tests"), ("refused", "a sandbox refusal")):
        n = sum(v for (a, _), v in after.items() if a == was)
        out.append(f"after {label}, the next round passed: {_share(after[(was, 'passed')], n)}")
    out.append(f"after lint issues, the next round had fewer: {_share(lint[True], lint.total())}")
    for action, runs in sorted(triage.items()):
        # typical, not total: a job stopped by a pause or a game counts the wait as well
        won, minutes = sum(ok for ok, _ in runs), median(m for _, m in runs)
        out.append(
            f"triage '{action}' saved the job: {_share(won, len(runs))}, "
            f"typically {minutes:.1f} min"
        )
    return out


def time_use(events: list[Event], now: float) -> list[str]:
    """How long the improvement loop spent in each state."""
    spent: Counter[str] = Counter()
    state, since = None, 0.0
    marks = {
        "improve.waiting": lambda e: f"waiting: {e.get('reason')}",
        "improve.started": lambda e: "running a plan",
        "optimize.started": lambda e: "running an experiment",
        "improve.finished": lambda e: "between jobs",
        "optimize.finished": lambda e: "between jobs",
        "up.started": lambda e: "between jobs",
        "up.stopped": lambda e: None,  # not running: nobody's time
    }
    for e in [*events, {"event": "up.stopped", "ts": now}]:
        name = marks.get(str(e.get("event")))
        if name is None:
            continue
        ts = float(e["ts"])
        if state:
            spent[state] += ts - since  # type: ignore[assignment]
        state, since = name(e), ts  # type: ignore[no-untyped-call]
    total = sum(spent.values())
    return [f"{s}: {t / 60:.0f} min ({t / total:.0%})" for s, t in spent.most_common(8) if total]


def flow(events: list[Event]) -> list[str]:
    by = Counter(str(e.get("event")) for e in events)
    calls: dict[str, list[float]] = defaultdict(list)
    for e in events:
        if e.get("event") == "model.call":
            calls[f"{e.get('agent')} on {e.get('model')}"].append(float(e.get("latency_ms", 0)))
    out = [
        f"art drafts {by['plan.proposed']}: {by['plan.rejected']} broke a rule, "
        f"{by['plan.returned']} sent back by the lead, {by['plan.accepted']} sent up, "
        f"{by['plan.adopted']} adopted",
        "log: " + ", ".join(f"{k} {v / len(events):.0%}" for k, v in by.most_common(4)),
    ]
    busiest = sorted(calls.items(), key=lambda kv: -median(kv[1]) * len(kv[1]))
    out += [
        f"model calls, {k}: {len(v)}, typically {median(v) / 1000:.0f} s" for k, v in busiest[:8]
    ]
    return out


def code_map(src: Path) -> list[str]:
    """Every module, its size and what it is for: where to start reading."""
    out = []
    for path in sorted(src.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        doc = (ast.get_docstring(ast.parse(text)) or "").split("\n\n")[0]
        name = path.relative_to(src).as_posix()
        out.append(f"{name} ({text.count(chr(10))} lines): {' '.join(doc.split())[:160]}")
    return out


def brief(store: Store, log: EventLog, src: Path) -> str:
    now = store.clock()
    events = read_since(log.path, now - WINDOW_S)
    board = [
        f"[{p['status']}] {p['key']} ({p['weight']:g}/10): {p['title']}"
        for p in proposals.board(store)
    ]
    found = [
        f"{'confirmed' if f.get('confirmed') else 'unconfirmed'}: {f['setting']}: {f['why']}"
        for f in optimize.summary(store)["findings"]
    ]
    sections = {
        "What retries achieve": retries(events),
        "Where the improvement loop's time goes": time_use(events, now),
        "How work flows": flow(events) if events else [],
        "Settings experiments": found,
        "Already on the board": board,
        "The code (src/colony)": code_map(src),
    }
    text = f"# Deep review brief: the last {WINDOW_S / 86400:.0f} days\n"
    for title, lines in sections.items():
        text += f"\n## {title}\n" + "\n".join(f"- {ln}" for ln in lines or ["nothing"]) + "\n"
    return text


# --- what Claude hands back ---------------------------------------------------------------------


def _plain(text: str) -> str:
    return " ".join(text.split())


def problems(findings: list[Finding], src: Path) -> list[str]:
    """Why these findings can't go on the board: anything in them that isn't so."""
    out = []
    if len(findings) > MAX_FINDINGS:
        out.append(f"{len(findings)} findings: keep the {MAX_FINDINGS} that matter most")
    keys = Counter(f.key for f in findings)
    out += [f"{k}: used {n} times" for k, n in keys.items() if n > 1]
    for f in findings:
        if not any(re.search(r"\d", e) for e in f.evidence):
            out.append(f"{f.key}: no number in its evidence")
        for q in f.code:
            try:
                path = check_path(Role.EFFICIENCY, src, q.file, write=False)
            except PolicyViolation as exc:
                out.append(f"{f.key}: {exc}")
                continue
            if not path.is_file():
                out.append(f"{f.key}: there is no {q.file}")
            elif _plain(q.text) not in _plain(path.read_text(encoding="utf-8")):
                out.append(f"{f.key}: {q.file} doesn't contain: {q.text[:80]}")
    return out


def submit(store: Store, log: EventLog, budget: ClaudeBudget, src: Path, raw: str) -> list[str]:
    """Put a review's findings on the board. Returns why not, or [] when they are on it.
    The list is the whole truth: an earlier deep finding that is missing counts as solved."""
    check_action(Role.EFFICIENCY, Action.CALL_CLAUDE)
    try:
        findings = TypeAdapter(list[Finding]).validate_json(raw)
    except ValidationError as exc:
        return [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
    if bad := problems(findings, src):
        return bad
    signals = [
        Signal(
            PREFIX + f.key,
            f.title,
            f.problem,
            [
                *f.evidence,
                *(f"{q.file}: {_plain(q.text)[:200]}" for q in f.code),
                *(f"{s.url}: {_plain(s.says)}" for s in f.sources),
            ],
            f.measure,
            f.weight,
            sorted({q.file for q in f.code}),
        )
        for f in findings
    ]
    proposals.report(store, "deep", signals)
    for f in findings:
        proposals.set_design(store, PREFIX + f.key, f.design)
    budget.record("deep.review")
    log.emit("deep.reviewed", agent=Role.EFFICIENCY.value, problems=[s.key for s in signals])
    return []
