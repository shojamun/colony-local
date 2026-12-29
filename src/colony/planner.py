"""Colony works on the dashboard's art like a small company. Each round:

1. **Stand-up** (code): the efficiency numbers and the notes sent to the manager.
2. **Strategy** (manager): what matters now, as a theme and a few assignments.
3. **Work** (art team): the art director picks the tool and briefs whoever uses it: the
   researcher finds free art, the executor draws, on a form that only allows what makes sense.
4. **Gate** (code): the art contract and quality's no-worse rules. A draft that fails goes
   straight back to the worker with the reason; no one else spends time on it.
5. **Review** (art director): looks at the draft, sends it back with feedback or sends it up.
6. **Decision** (best-practice reviewer): compares it with the art in use. Adopted art goes
   live on the dashboard at once.

The reporter writes the plan up at the end. No agent code runs here: a draft is data, checked
before use. `art_direction` has what each of them is asked.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from colony import efficiency, memory, reporter
from colony.art_direction import (
    Assignment,
    Strategy,
    critique,
    review,
    strategy,
)
from colony.art_direction import desk as new_desk
from colony.art_gate import check
from colony.art_tools import Draft, direct, make
from colony.floor import art
from colony.health import Staff
from colony.improve import ALIVE_KEY
from colony.logs import EventLog
from colony.models import SMART_MODEL, ModelClient
from colony.schemas import Message, Role
from colony.store import Store
from colony.studio.desk import DRAFTS as DRAFTS
from colony.studio.desk import SEND_BACKS as SEND_BACKS
from colony.studio.desk import Desk, Outcome, Review, compact, produce
from colony.studio.library import Library
from colony.studio.team import mistaken, not_it

# --- the loop ---------------------------------------------------------------------------------


@dataclass
class SlotState:
    notes: list[str] = field(default_factory=list)
    adopted: list[int] = field(default_factory=list)  # rounds whose candidate was adopted


MAX_NOTES = 6


def digest(notes: list[Message]) -> list[str]:
    """The notes a manager should act on, most repeated first. Efficiency alerts are left out:
    the stand-up already gives the current ones."""
    seen: Counter[str] = Counter()
    for m in notes:
        if m.sender is Role.QUALITY:
            for issue in m.body.get("issues", []):
                # "art_idle.py: smallest change: art() is 167 lines" -> the same issue each time
                seen["Quality review: " + re.sub(r"\d+", "N", str(issue))[:160]] += 1
        elif m.sender is Role.SQUAD_LEAD:
            text = re.sub(r"^Squad \d+: |, round \d+", "", str(m.body.get("text", "")))
            seen["Squad lead: " + re.sub(r"\d+ test", "test", text)[:160]] += 1
        elif m.sender is not Role.EFFICIENCY and m.body.get("text"):
            seen[str(m.body["text"])[:160]] += 1
    return [f"{t} ({n}x)" if n > 1 else t for t, n in seen.most_common(MAX_NOTES)]


@dataclass
class Director:
    store: Store
    log: EventLog
    client: ModelClient
    home: Path
    goal: str
    slots: list[str]
    rounds: int = 2
    model: str = SMART_MODEL
    states: dict[str, SlotState] = field(default_factory=dict)
    library: Library | None = None  # free art to choose from; by default under `home`
    staff: Staff | None = None  # squad leads, efficiency, resolver: ticked between drafts
    briefing: str = ""  # the latest stand-up, for the manager
    plan: dict[str, Any] = field(default_factory=dict)  # progress, saved after every step

    def __post_init__(self) -> None:
        self.library = self.library or Library(self.home / "art-library", self.log)

    @property
    def checkpoint(self) -> Path:
        return self.home / "plans" / "current.json"

    def _save(self) -> None:
        """Save progress after every step, so a stopped plan carries on where it was."""
        self.plan["states"] = {
            s: {"notes": st.notes, "adopted": st.adopted} for s, st in self.states.items()
        }
        self.checkpoint.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.checkpoint.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.plan, indent=1), encoding="utf-8")
        os.replace(tmp, self.checkpoint)  # never a half-written checkpoint
        self._beat()

    def _beat(self) -> None:
        """Tell the improvement loop a plan is running, so it doesn't start another."""
        self.store.kv_set(ALIVE_KEY, str(self.store.clock()))

    @classmethod
    def saved_plan(cls, home: Path) -> dict[str, Any] | None:
        path = home / "plans" / "current.json"
        try:
            plan = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return plan if isinstance(plan, dict) and plan.get("round") else None

    @property
    def art_dir(self) -> Path:
        return self.home / "art"

    def current(self) -> art.Art:
        return art.load(self.art_dir)

    def run(self, resume: bool = False) -> Path:
        """Run the plan. With `resume`, carry on from the saved checkpoint: a strategy
        already set and assignments already decided are not done again."""
        saved = self.saved_plan(self.home) if resume else None
        if saved:
            self.plan = saved
            self.goal, self.slots = saved["goal"], saved["slots"]
            self.rounds, self.model = saved["rounds"], saved["model"]
            for s, st in saved.get("states", {}).items():
                self.states[s] = SlotState(list(st["notes"]), list(st["adopted"]))
            self.log.emit(
                "plan.resumed",
                agent="manager",
                round=saved["round"],
                decided=saved.get("decided", []),
            )
        else:
            self.plan = {
                "goal": self.goal,
                "slots": self.slots,
                "rounds": self.rounds,
                "model": self.model,
                "start": time.time(),
                "stamp": time.strftime("%Y%m%d-%H%M%S"),
                "round": 1,
                "decided": [],
            }
            self.log.emit(
                "plan.started",
                agent="manager",
                goal=self.goal[:200],
                slots=self.slots,
                rounds=self.rounds,
            )
        start, stamp = float(self.plan["start"]), str(self.plan["stamp"])
        for slot in self.slots:  # a fresh plan builds on where the last one left the slot
            self.states.setdefault(slot, SlotState(notes=memory.last_notes(self.store, slot)))
        self._save()
        try:
            for n in range(int(self.plan["round"]), self.rounds + 1):
                self.round(n)
                self.plan.update(round=n + 1, decided=[], strategy=None)
                self._save()
        finally:
            self.store.kv_set(ALIVE_KEY, "")  # stopped or done: not running any more
        adopted = {s: st.adopted for s, st in self.states.items()}
        self.log.emit("plan.finished", agent="manager", summary=compact(adopted))
        context = {
            "purpose": "Colony improves the dashboard's art: the manager sets a strategy, "
            "the art team finds or draws, a gate checks the rules, the art director reviews, and "
            "the best-practice reviewer decides whether to adopt them",
            "goal": self.goal,
            "rounds": self.rounds,
            "adopted_slots_by_round": adopted,
            "slots_never_adopted": [s for s, st in self.states.items() if not st.adopted],
        }
        r = reporter.build(
            self.store,
            self.log,
            start,
            title=f"Art direction ({stamp})",
            context=context,
            client=self.client,
            model=self.model,
        )
        r["art_direction"] = {
            "goal": self.goal,
            "adopted": adopted,
            "notes": {s: st.notes for s, st in self.states.items()},
        }
        path = reporter.save(r, self.home / "reports", self.log)
        self.checkpoint.unlink(missing_ok=True)  # finished: nothing to resume
        return path

    def standup(self, n: int) -> str:
        """What the manager hears before setting a strategy: the efficiency agent's numbers and
        alerts, and the notes sent to it since the last meeting."""
        if self.staff:
            self.staff.tick(self.store.clock())
        parts: list[str] = []
        eff = efficiency.latest(self.store)
        if eff:
            r = eff["rates"]
            nums = ", ".join(
                f"{k.replace('_', ' ')} {v:.0%}" for k, v in r.items() if v is not None
            )
            if nums:
                parts.append(f"Efficiency (last {eff['window_min']} min): {nums}.")
            parts += [f"Efficiency alert: {a['text']}" for a in eff.get("alerts", [])]
        notes = digest(self.store.unread(Role.MANAGER))
        if notes:
            parts.append("Notes from your team:\n" + "\n".join(f"- {t}" for t in notes))
        self.briefing = "Stand-up from your team:\n" + "\n".join(parts) if parts else ""
        self.log.emit(
            "plan.standup",
            agent="manager",
            round=n,
            text=self.briefing[:1500],
            read=len(notes),
            notes={s: len(st.notes) for s, st in self.states.items()},
        )
        return self.briefing

    def round(self, n: int) -> None:
        desk = new_desk(self.client, self.log, self.goal, self.model)
        if self.plan.get("strategy"):  # decided before a stop
            todo = Strategy.model_validate(self.plan["strategy"])
        else:
            self.standup(n)
            reports = {s: memory.headline(memory.recall(self.store, s)) for s in self.slots}
            todo = strategy(desk, self.slots, self.current(), reports, self.briefing)
            self.plan["strategy"] = todo.model_dump()
            self._save()
            self.log.emit(
                "plan.strategy",
                agent="manager",
                round=n,
                theme=todo.theme,
                assignments=[f"{a.slot}: {a.objective}" for a in todo.assignments],
                summary=f"{todo.theme} ({', '.join(a.slot for a in todo.assignments)})",
            )
        decided: list[str] = self.plan.setdefault("decided", [])
        waiting = [a for a in todo.assignments if a.slot not in decided]
        if not waiting:
            return
        # the squad is on the floor while it works: leads and the dashboard go by `worker`
        squad = self.log.bind(worker=f"art-{self.plan['stamp']}")
        squad.emit("worker.started", model=self.model)
        try:
            for task in waiting:
                self._assignment(n, task, todo.theme, desk, squad)
                decided.append(task.slot)
                self._save()
        finally:
            squad.emit("worker.stopped")

    def _assignment(
        self, n: int, task: Assignment, theme: str, desk: Desk, squad: EventLog
    ) -> None:
        """One assignment from first draft to decision."""
        slot, job = task.slot, f"art {task.slot} r{n}"
        ids = {"job": job, "task_id": f"art-{self.plan['stamp']}-r{n}-{slot}"}
        current = self.current()
        squad.emit("job.submitted", **ids)
        squad.emit("worker.claimed", agent="manager", **ids)
        squad.emit("job.started", model=self.model, **ids)
        done = self._work(n, task, theme, desk, squad, current)
        candidate, report = done.result, done.report
        squad.emit(
            "worker.finished",
            level="info" if candidate else "warn",
            stage="done" if candidate else "failed",
            attempts=done.drafts,
            **ids,
        )
        self.log.emit("squad.job_report", agent="squad_lead", round=n, slot=slot, text=report)
        if candidate is None:
            self.log.emit(
                "plan.kept", agent="art_director", round=n, slot=slot, reason=report[:300]
            )
            self.states[slot].notes = [f"Art director: {report}"]
            self._remember(n, task, "kept the art in use", "art_director", report)
            return
        self._decide(n, task, desk, current, candidate, report, done.draft)

    def _work(
        self,
        n: int,
        task: Assignment,
        theme: str,
        desk: Desk,
        squad: EventLog,
        current: art.Art,
    ) -> Outcome[Draft, art.Art]:
        """The art director briefs the work and looks at every draft that passes the gate."""
        library, slot = self.library, task.slot
        assert library is not None
        tool, order = direct(desk, task, theme, current, squad)

        def drafted(feedback: str, last: Draft | None) -> Draft | None:
            made = make(desk, task, theme, current, library, tool, order, feedback, last, squad)
            if self.staff:
                self.staff.tick(self.store.clock())
            self._beat()
            return made

        def judged(made: Draft, new: art.Art, asked: str) -> Review:
            if order and order.kind == "object":
                prop = new.props.props[task.where].sprite
                others = [name.replace("_", " ") for name in current.props.props]
                if seen := mistaken(desk, order, prop, others):
                    return not_it(order.name, seen)
            return review(desk, task, made.idea, current, new, made.tool, asked, squad)

        def noted(what: str, k: int, why: str, made: Draft | None) -> None:
            by, log = "art_director", self.log
            if what in ("proposed", "rejected"):  # the drafts of whoever made them
                by, log = "researcher" if made and made.tool == "find" else "executor", squad
            log.emit(
                {
                    "proposed": "plan.proposed",
                    "rejected": "plan.rejected",
                    "accepted": "plan.accepted",
                    "returned": "plan.returned",
                }[what],
                agent=by,
                round=n,
                slot=slot,
                attempt=k,
                tool=made.tool if made else tool,
                reason=why[:300],
            )

        notes = self.states[slot].notes
        before = (
            "Notes from the last review:\n" + "\n".join(f"- {x}" for x in notes) if notes else ""
        )
        return produce(drafted, lambda d: check(slot, d.data, current), judged, noted, before)

    def _decide(
        self,
        n: int,
        task: Assignment,
        desk: Desk,
        current: art.Art,
        new: art.Art,
        report: str,
        made: Draft | None,
    ) -> None:
        slot = task.slot
        past = memory.scores(memory.recall(self.store, slot))
        verdict = critique(desk, slot, current, new, past)
        now, score = verdict["score_now"], verdict["score_candidate"]
        self.states[slot].notes = verdict["notes"]
        self.log.emit(
            "plan.reviewed",
            agent="best_practice",
            round=n,
            slot=slot,
            score=f"{now:g} -> {score:g}",
            reason="; ".join(verdict["notes"])[:300],
        )
        if not verdict["adopt"]:
            why = f"the reviewer found it no better ({now:g} vs {score:g})"
            self.log.emit("plan.kept", agent="best_practice", round=n, slot=slot, reason=why)
            self._remember(n, task, "kept the art in use", "best_practice", why, score)
            return
        self.art_dir.mkdir(parents=True, exist_ok=True)
        data = getattr(new, slot).model_dump()
        (self.art_dir / f"{slot}.json").write_text(json.dumps(data), encoding="utf-8")
        if made and made.piece and made.piece.source:
            self._credit(f"{slot}: {task.where}", made.piece.source)
        self.states[slot].adopted.append(n)
        self._remember(n, task, "adopted", "best_practice", report, score)
        self.log.emit(
            "plan.adopted", agent="best_practice", round=n, slot=slot, score=score, reason=report
        )

    def _credit(self, what: str, source: dict[str, str]) -> None:
        """Keep where found art came from, beside the art."""
        path = self.art_dir / "credits.json"
        have = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        path.write_text(json.dumps({**have, what: source}, indent=1), encoding="utf-8")

    def _remember(
        self, n: int, task: Assignment, outcome: str, by: str, reason: str, score: Any = None
    ) -> None:
        memory.remember(
            self.store,
            task.slot,
            plan=str(self.plan.get("stamp", "")),
            round=n,
            outcome=outcome,
            by=by,
            reason=reason,
            spec=task.objective,
            score=score,
            notes=self.states[task.slot].notes,
        )
