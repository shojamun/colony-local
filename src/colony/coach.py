"""The coach: Colony measures its own teams when idle, and works on the weakest one.

measure  every team on the evals, one case at a time, again when its code or a case changed.
         Several cases lost for good since the last time become a plan on the board
pick     the team with the most misses that isn't resting
plan     a model reads some of the misses and the team's prompts, and plans up to three rewrites
         (`prompting`). They go on the board, where the user can decline them
suggest  when those are used up, one short instruction for the team instead. A model decides
         anything only in these two steps, and it can only write words
look     does it help on the cases it was written for? Most ideas end here, for a few calls
prove    every case with and without it, alternately, up to three times if it may be better but
         that could be luck. It is adopted only if the gain is unlikely
         to be luck, cases it was never shown gain too, and no more wrong results get through

An instruction is data: a text in the store that the team's prompts start with, in use from the
next request on. A rewritten prompt is part of the program: once proven, the `builder` opens a
pull request with the numbers. Neither can change what the code does, the rules or the cases.
The work is cut into single cases, or a few side by side, and all of its state is stored, so it
stops for a request, and a restart loses only those.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any

import httpx

from colony import proposals
from colony.config import fingerprint
from colony.logs import EventLog
from colony.models import SECOND_MODEL
from colony.prompting import Idea, Prompt, Proven, keep, plan, proven, runs, wearing, write
from colony.proof import both_ways, shown, verdict
from colony.schemas import Message, Role
from colony.scorecard import Case, Said
from colony.store import Store
from colony.studio.desk import Desk, form, text
from colony.turns import Turns

STATE_KEY = "coach:state"
IDLE_S = 600.0  # a person may still be asking things
SLICE_S = 600.0  # then the rest of Colony gets a turn
REMEASURE_S = 14 * 86400.0
REST_S = 6 * 3600.0  # for a team whose last idea failed, doubled with each more
LONGEST_REST_S = 3 * 86400.0
ROUNDS = 3  # of all cases for an idea that may be better: a small gain needs more tries to show
PLANS = 3  # sets of plans for a team, until its code changes
WAITS_S = 14 * 86400.0  # how long a proven rewrite keeps its team from being changed again
LEAST_MISSES = 4  # with fewer, there is little to win
SHOWN = 6  # misses the model gets to see, and that an idea is first tried on
LONGEST = 400  # characters of advice
LOST = 3  # cases, each lost twice, that make a team worse than it was
WORDS = 700  # of each thing an agent wrote, for the planner
KEPT = 20  # finished trials to remember


@dataclass(frozen=True)
class Unit:
    """What can be given advice, the evals it answers for, and the code its results come from."""

    name: str
    groups: tuple[str, ...]
    code: tuple[str, ...]
    does: str
    prompts: tuple[str, ...]  # what it is told, and what may be rewritten
    at_once: int = 1  # cases side by side: worth it where two models take turns (`turns`)


# cheapest first
UNITS = (
    Unit(
        "front_desk",
        ("route",),
        ("frontdesk", "teams"),
        "plans which team does what",
        ("frontdesk._PLAN",),
    ),
    Unit(
        "leads",
        ("split",),
        ("crew", "teams"),
        "splits a team's work among helpers",
        ("crew._SPLIT",),
    ),
    Unit(
        "quality",
        ("check",),
        ("frontdesk",),
        "checks results against the request",
        ("frontdesk._CHECK",),
    ),
    Unit(
        "colony",
        ("plan",),
        ("asked", "surgery", "page"),
        "finds where in Colony's code a change must be made, and plans it",
        ("asked._WHERE", "asked._READ", "asked._HOW"),
    ),
    Unit("writing", ("writing",), ("teams",), "writes texts", ("teams._WRITE",)),
    Unit(
        "research",
        ("research",),
        ("research", "gather", "web"),
        "answers from web pages",
        ("research._NEXT", "research._ANSWER"),
    ),
    Unit(
        "art",
        ("art",),
        ("teams", "studio"),
        "finds or draws pixel art",
        ("teams._ORDER", "studio.team._DIRECT", "studio.team._PICK", "studio.team._DRAW"),
    ),
    Unit(
        "experts",
        ("expert",),
        ("experts",),
        "answers hard questions",
        ("experts._RULES", "experts._ANSWER", "experts._SETTLE"),
    ),
    Unit(
        "code",
        ("accept", "code"),
        ("codeteam", "testwriter", "pipeline", "manager", "agents", "sandbox"),
        "writes the spec and the tests of small Python modules",
        ("codeteam._BRIEF", "testwriter._WRITE"),
        at_once=6,
    ),
)
_SHARED = ("models", "coding", "studio/desk", "scorecard")

Advice = Callable[[str], str]  # a unit's name -> what its prompts start with


def advice_from(store: Store) -> Advice:
    """The advice in use, read anew each time: adopted advice needs no restart."""
    return lambda unit: store.kv_get(f"advice:{unit}") or ""


_SUGGEST = """One of our teams {does}. It is tested with fixed requests. These went wrong:

{misses}
{now}{tried}
Write one instruction that would have prevented as many of these as possible. The team's prompts
will start with it, for every request, also for ones it handles well now.
- cause: what the misses have in common, from what you see here
- advice: the instruction, in one to three short sentences. General: it mentions none of these
  requests, as others will be used to test it. Say what to do, not only what to avoid"""


@dataclass
class Coach:
    """`once(advice, case)` runs one case with this advice in force."""

    store: Store
    log: EventLog
    desk: Desk
    cases: list[Case]
    once: Callable[[Advice, Case], Said]
    interrupted: Callable[[], bool]
    watch: Callable[[Case], tuple[Said, list[str]]] | None = None  # as it is now, with their words
    baseline: dict[str, str] = field(default_factory=dict)  # case -> verdict, before any run
    code: dict[str, str] = field(
        default_factory=lambda: {u.name: fingerprint((*_SHARED, *u.code)) for u in UNITS}
    )
    turns: Turns = field(default_factory=Turns)
    label: str = "testing the teams and working on the weakest"

    # --- state ------------------------------------------------------------------------------

    def _state(self) -> dict[str, Any]:
        empty: dict[str, Any] = {"scores": {}, "trial": None, "rest": {}, "done": [], "plans": {}}
        return empty | dict(json.loads(self.store.kv_get(STATE_KEY) or "{}"))

    def _save(self, state: dict[str, Any]) -> None:
        self.store.kv_set(STATE_KEY, json.dumps(state))

    def _cases(self, unit: Unit) -> list[Case]:
        return [c for c in self.cases if c.group in unit.groups]

    def _print(self, unit: Unit) -> str:
        """Changes when anything does that the unit's results depend on."""
        h = hashlib.sha256(self.code[unit.name].encode())
        for c in self._cases(unit):
            h.update(json.dumps(dict(c.data), sort_keys=True, default=str).encode())
        h.update((self.store.kv_get(f"advice:{unit.name}") or "").encode())
        return h.hexdigest()[:16]

    # --- what to do next, in code ------------------------------------------------------------

    def _unmeasured(self, state: dict[str, Any], now: float) -> tuple[Unit, list[Case]] | None:
        for unit in UNITS:
            s = state["scores"].get(unit.name, {})
            old = s.get("print") != self._print(unit) or now - s.get("ts", 0) > REMEASURE_S
            if todo := [c for c in self._cases(unit) if old or c.key not in s["cases"]]:
                return unit, todo[: unit.at_once]
        return None

    def _weakest(self, state: dict[str, Any], now: float) -> Unit | None:
        ready = []
        for unit in UNITS:
            s = state["scores"].get(unit.name, {})
            if s.get("print") != self._print(unit) or len(s["cases"]) < len(self._cases(unit)):
                continue  # not measured as it is now
            missed = self._misses(state, unit)
            rest = state["rest"].get(unit.name, {}).get("until", 0)
            busy = self._waiting(state, unit, now) and not state["trial"]
            if len(missed) < LEAST_MISSES or busy:
                continue
            if any(map(shown, missed)) and now >= rest:
                ready.append((len(missed) / len(self._cases(unit)), unit))
        return max(ready, key=lambda r: r[0])[1] if ready else None

    def _misses(self, state: dict[str, Any], unit: Unit) -> list[Case]:
        got = state["scores"].get(unit.name, {}).get("cases", {})
        return [c for c in self._cases(unit) if got.get(c.key, ["pass"])[0] != "pass"]

    def due(self, now: float, idle_since: float) -> bool:
        if not self.cases or now - idle_since < IDLE_S:
            return False
        state = self._state()
        return bool(state["trial"] or self._unmeasured(state, now) or self._weakest(state, now))

    def trial(self, now: float) -> str:
        """Work for a slice of time, or until someone needs Colony."""
        did = "nothing to do"
        end = now + SLICE_S
        while (t := self.store.clock()) < end and not self.interrupted():
            state = self._state()
            if state["trial"]:
                did = self._try(state, t)
            # a weak team needn't wait until the slowest one is measured too
            elif unit := self._weakest(state, t):
                did = self._suggest(state, unit, t)
            elif todo := self._unmeasured(state, t):
                did = self._measure(state, *todo, t)
            else:
                break
        return did

    # --- measure ------------------------------------------------------------------------------

    def _run(self, case: Case, advice: Advice) -> Said:
        try:
            return self.once(advice, case)
        except httpx.TransportError:
            raise  # the model server went away: that says nothing about the team
        except Exception as e:  # a crash on a case is a result too
            return "fail", f"crashed: {e!r}"

    def _measure(self, state: dict[str, Any], unit: Unit, cases: list[Case], now: float) -> str:
        s = state["scores"].get(unit.name, {})
        mark = self._print(unit)
        if s.get("print") != mark or now - s.get("ts", 0) > REMEASURE_S:
            before = {k: v[0] for k, v in s.get("cases", {}).items()}
            if s.get("before") and len(before) < len(self._cases(unit)):
                before = s["before"]  # it changed again before it was measured in full
            s = {"print": mark, "ts": now, "cases": {}, "lost": []}
            s["before"] = before or {
                c.key: self.baseline[c.key] for c in self._cases(unit) if c.key in self.baseline
            }
            state["scores"][unit.name] = s
        now_in_use = advice_from(self.store)

        def tested(case: Case) -> Said:
            got = self._run(case, now_in_use)
            if got[0] != "pass" and s["before"].get(case.key) == "pass":
                again = self._run(case, now_in_use)  # once is no proof
                got = again if again[0] == "pass" else got
            return got

        results = self.turns.side_by_side([partial(tested, c) for c in cases])
        for case, got in zip(cases, results, strict=True):
            if got[0] != "pass" and s["before"].get(case.key) == "pass":
                s["lost"].append(case.key)
            s["cases"][case.key] = [got[0], got[1][:300]]
        if len(s["cases"]) == len(self._cases(unit)):
            self._measured(state, unit)
        self._save(state)
        return "tested " + ", ".join(
            f"{c.key}: {r[0]}" for c, r in zip(cases, results, strict=True)
        )

    def _measured(self, state: dict[str, Any], unit: Unit) -> None:
        s = state["scores"][unit.name]
        right = sum(v[0] == "pass" for v in s["cases"].values())
        wrong = sum(v[0] == "misled" for v in s["cases"].values())
        self.log.emit(
            "coach.measured", agent="efficiency", unit=unit.name,
            passed=right, of=len(s["cases"]), misled=wrong, lost=s["lost"],
        )  # fmt: skip
        if len(s["lost"]) < LOST:
            return
        # only code can have done this, and code is changed in a PR: a plan for the board
        why = [f"{k}: {s['cases'][k][0]}, {s['cases'][k][1]}"[:200] for k in s["lost"]]
        body = {"needs_system_change": True, "signature": f"worse results: {unit.name}"}
        body |= {"seen": len(why), "examples": why}
        self.store.post(
            Message(kind="note", sender=Role.EFFICIENCY, recipient=Role.LOG_REVIEWER, body=body)
        )
        self.log.emit(
            "coach.worse", level="warn", agent="efficiency", unit=unit.name, lost=s["lost"]
        )

    # --- plan and rewrite ---------------------------------------------------------------------

    def _ideas(self, state: dict[str, Any], unit: Unit) -> list[Idea]:
        """The plans for this team that weren't tried yet and nobody declined."""
        mine = state["plans"].get(unit.name, {})
        if mine.get("print") != self._print(unit):
            return []
        left = [Idea(**i) for i in mine["ideas"] if i["key"] not in mine["used"]]
        choice = {i.key: proposals.decision(self.store, i.key) for i in left}
        return sorted(
            (i for i in left if choice[i.key] != "declined"),
            key=lambda i: choice[i.key] != "accepted",
        )

    def _waiting(self, state: dict[str, Any], unit: Unit, now: float) -> list[dict[str, Any]]:
        """Proven rewrites that aren't in the program yet: more on top would only collide."""
        return [
            i
            for i in state["plans"].get(unit.name, {}).get("ideas", [])
            if (p := proven(self.store, i["key"]))
            and p.old == Prompt(p.prompt).now()
            and now - p.ts < WAITS_S
            and proposals.decision(self.store, i["key"]) != "declined"
        ]

    def _plan(self, state: dict[str, Any], unit: Unit, now: float) -> str:
        """Up to three rewrites for the team that needs it most, on the board."""
        got = state["scores"][unit.name]["cases"]
        cases = [c for c in self._cases(unit) if shown(c)]
        told = [(c, (str(c.data["request"]), ", ".join(got[c.key]))) for c in cases]
        misses = [(t[0], self._watched(c) or t[1]) for c, t in told if got[c.key][0] != "pass"][
            :SHOWN
        ]
        hits = [t for c, t in told if got[c.key][0] == "pass"][:SHOWN]
        tried = [
            f"{d['advice']}: {d['why']}"
            for d in state["done"]
            if d["unit"] == unit.name and d.get("key") and not d["adopted"]
        ]
        before = state["plans"].get(unit.name, {})
        declined = before.get("declined", []) + [
            i["title"]
            for i in before.get("ideas", [])
            if proposals.decision(self.store, i["key"]) == "declined"
        ]
        tried += [f"{title}: the user doesn't want it" for title in declined]
        score = sum(v[0] == "pass" for v in got.values()), len(got)
        mark = self._print(unit)
        nth = before.get("nth", 0) + 1 if before.get("print") == mark else 1
        # each set by the other model: they see different things
        desk = self.desk if nth % 2 else replace(self.desk, model=SECOND_MODEL)
        stamp = f"{mark[:6]}{nth}"
        ideas = plan(
            desk, unit.name, unit.does, unit.prompts, misses, hits, score, tried[-6:], stamp
        )
        ideas = [i for i in ideas if i.title not in declined]
        kept = self._waiting(state, unit, now)
        state["plans"][unit.name] = {
            "print": mark, "nth": nth, "ideas": [*kept, *(i.__dict__ for i in ideas)],
            "used": [i["key"] for i in kept], "declined": declined,
        }  # fmt: skip
        self._save(state)
        self._to_board(state)
        self.log.emit(
            "coach.planned", agent="efficiency", unit=unit.name, plans=[i.title for i in ideas]
        )
        return f"planned {len(ideas)} rewrites for {unit.name}"

    def _watched(self, case: Case) -> str:
        """The case once more, with what the agents wrote. "3 pieces instead of 1" alone left the
        planner guessing. "" when it goes right this time."""
        if self.watch is None:
            return ""
        try:
            got, words = self.watch(case)
        except httpx.TransportError:
            raise
        except Exception:
            return ""
        if got[0] == "pass":
            return ""
        wrote = "".join(f"\n  The {w[:WORDS]}" for w in words[:4])
        return f"{got[0]}, {got[1]}{wrote}"

    def _to_board(self, state: dict[str, Any]) -> None:
        signals = []
        for unit in UNITS:
            mine = state["plans"].get(unit.name, {})
            for i in mine.get("ideas", []):
                trial = state["trial"] or {}
                tried = i["key"] in mine["used"] and trial.get("key") != i["key"]
                if tried and proven(self.store, i["key"]) is None:
                    continue  # no better: it closes
                got = [v[0] for v in state["scores"][unit.name]["cases"].values()]
                signals.append(
                    proposals.Signal(
                        i["key"], i["title"], i["cause"],
                        [f"{unit.name}: {got.count('pass')} of {len(got)} tests right",
                         f"change to {i['prompt']}: {i['change']}"],
                        "more tests right than luck explains, also ones it was never shown, and no "
                        "more wrong results handed over", 8, [Prompt(i["prompt"]).path],
                    )
                )  # fmt: skip
        proposals.report(self.store, "ai", signals)

    def _rewrite(self, state: dict[str, Any], unit: Unit, idea: Idea, now: float) -> str:
        state["plans"][unit.name]["used"].append(idea.key)
        requests = [str(c.data["request"]) for c in self._cases(unit)]
        new, why = write(self.desk, idea, unit.does, requests)
        if why:
            return self._finish(state, unit, idea.title, False, why, now, idea.key)
        seen = [c for c in self._misses(state, unit) if shown(c)][:SHOWN]
        state["trial"] = {
            "unit": unit.name, "advice": idea.title, "stage": "look", "pairs": {},
            "todo": [[c.key, "new"] for c in seen], "print": self._print(unit),
            "key": idea.key, "prompt": idea.prompt, "text": new,
        }  # fmt: skip
        self._save(state)
        self.log.emit("coach.trying", agent="efficiency", unit=unit.name, advice=idea.title)
        return f"trying a rewrite for {unit.name}"

    # --- suggest and try ----------------------------------------------------------------------

    def _suggest(self, state: dict[str, Any], unit: Unit, now: float) -> str:
        if ideas := self._ideas(state, unit):
            return self._rewrite(state, unit, ideas[0], now)
        plans = state["plans"].get(unit.name, {})
        if plans.get("print") != self._print(unit) or plans["nth"] < PLANS:
            return self._plan(state, unit, now)
        missed = [c for c in self._misses(state, unit) if shown(c)][:SHOWN]
        got = state["scores"][unit.name]["cases"]
        lines = [
            f"- They asked: {c.data['request']}\n  Result: {got[c.key][0]}, {got[c.key][1]}"
            for c in missed
        ]
        inuse = self.store.kv_get(f"advice:{unit.name}")
        failed = [
            d["advice"]
            for d in state["done"]
            if d["unit"] == unit.name and not d["adopted"] and not d.get("key")
        ]
        prompt = _SUGGEST.format(
            does=unit.does,
            misses="\n".join(lines),
            now=f"\nThe instruction it has now, which yours replaces: {inuse}\n" if inuse else "",
            tried="\nTried before, and no better:\n" + "\n".join(f"- {a}" for a in failed[-5:])
            if failed
            else "",
        )
        said = self.desk.ask(
            "efficiency", prompt, form({"cause": text(400), "advice": text(LONGEST)}), 600
        )
        words = said["advice"].strip() if said else ""
        if why := _unusable(words, missed, failed):
            return self._finish(state, unit, words, False, why, now)
        state["trial"] = {
            "unit": unit.name, "advice": words, "stage": "look", "pairs": {},
            "todo": [[c.key, "new"] for c in missed], "print": self._print(unit),
        }  # fmt: skip
        self._save(state)
        self.log.emit("coach.trying", agent="efficiency", unit=unit.name, advice=words)
        return f"trying an idea for {unit.name}"

    def _try(self, state: dict[str, Any], now: float) -> str:
        t = state["trial"]
        unit = next(u for u in UNITS if u.name == t["unit"])
        every = {c.key: c for c in self._cases(unit)}
        if t["print"] != self._print(unit):  # half of it would compare two programs
            state["trial"] = None
            self._save(state)
            return f"dropped a trial: the code of {unit.name} changed"
        arm = t["todo"][0][1]  # one way at a time: a rewritten prompt is worn by the whole program
        batch = [x for x in t["todo"][: 2 * unit.at_once] if x[1] == arm][: unit.at_once]
        t["todo"] = [x for x in t["todo"] if x not in batch]
        nth = batch[0][2] if len(batch[0]) > 2 else 1
        inuse = advice_from(self.store)

        def new(name: str) -> str:
            return str(t["advice"]) if name == unit.name else inuse(name)

        rewritten = arm == "new" and t.get("prompt")
        advice = new if arm == "new" and not rewritten else inuse
        with wearing(t["prompt"], t["text"]) if rewritten else nullcontext():
            results = self.turns.side_by_side(
                [partial(self._run, every[x[0]], advice) for x in batch]
            )
        for (key, *_), got in zip(batch, results, strict=True):
            pair = key if nth == 1 else f"{key} #{nth}"
            t["pairs"].setdefault(pair, {})[arm] = got[0]
            t.setdefault("why", {})[f"{pair} {arm}"] = got[1][:300]
        did = f"tried an idea for {unit.name} on {', '.join(x[0] for x in batch)}"
        both = {k: p for k, p in t["pairs"].items() if len(p) == 2}
        wins = sum(p["new"] == "pass" != p["now"] for p in both.values())
        losses = sum(p["now"] == "pass" != p["new"] for p in both.values())
        if t["stage"] == "prove" and losses >= wins + 3:  # it won't come back from that
            t["todo"] = []
        if t["todo"]:
            self._save(state)
            return did
        if t["stage"] == "look":
            helped = sum(p["new"] == "pass" for p in t["pairs"].values())
            if helped * 3 < len(t["pairs"]):
                why = f"it helped in {helped} of the {len(t['pairs'])} cases it was written for"
                return self._finish(state, unit, t["advice"], False, why, now, t.get("key", ""))
            # from the start, both ways: the misses were picked for having gone wrong once
            t |= {"stage": "prove", "pairs": {}, "why": {}}
            t["todo"] = both_ways(every, 1)
            self._save(state)
            return did
        seen = {k for k in both if shown(every[k.split(" #")[0]])}
        better, why = verdict(both, seen)
        if not better and wins > losses and nth < ROUNDS:
            t["todo"] = both_ways(every, nth + 1)
            self._save(state)
            return f"{did}. {why}, so once more"
        if better and t.get("prompt"):
            changed = [
                f"{k}: {p['now']} -> {p['new']}" for k, p in both.items() if p["now"] != p["new"]
            ]
            now_text = Prompt(t["prompt"]).now()
            keep(self.store, t["key"], Proven(t["prompt"], now_text, t["text"], why, changed, now))
        elif better:
            self.store.kv_set(f"advice:{unit.name}", t["advice"])
            state["scores"][unit.name] = {
                "print": self._print(unit), "ts": now, "lost": [], "before": {},
                "cases": {k: [p["new"], t["why"][f"{k} new"]]
                          for k, p in both.items() if k in every},
            }  # fmt: skip
        return self._finish(state, unit, t["advice"], better, why, now, t.get("key", ""))

    def _finish(
        self, state: dict[str, Any], unit: Unit, advice: str, adopted: bool, why: str, now: float,
        key: str = "",
    ) -> str:  # fmt: skip
        """`key`: the plan it was. The next plan for the team needn't wait for a rest."""
        misses = 0 if adopted else state["rest"].get(unit.name, {}).get("misses", 0) + 1
        rest = min(REST_S * 2 ** (misses - 1), LONGEST_REST_S) if misses else 0
        if key and not adopted and self._ideas(state, unit):
            misses, rest = misses - 1, 0
        state["rest"][unit.name] = {"misses": misses, "until": now + rest}
        entry = {"unit": unit.name, "advice": advice, "adopted": adopted, "why": why, "ts": now}
        entry |= {"key": key} if key else {}
        state["done"] = [*state["done"], entry][-KEPT:]
        state["trial"] = None
        self._save(state)
        if key:
            self._to_board(state)
        event = "coach.adopted" if adopted else "coach.rejected"
        self.log.emit(event, agent="efficiency", unit=unit.name, advice=advice, reason=why)
        return f"{'adopted' if adopted else 'rejected'} an idea for {unit.name}: {why}"


def _unusable(advice: str, cases: list[Case], failed: list[str]) -> str:
    """Why this can't be tried, or ""."""
    if len(advice) < 20:
        return "no usable instruction came back"
    if advice in failed:
        return "it was tried before"
    said = runs(advice)
    if any(said & runs(str(c.data["request"])) for c in cases):
        return "it repeats one of the test requests"
    return ""


def summary(store: Store) -> dict[str, Any]:
    """For the History tab."""
    state = json.loads(store.kv_get(STATE_KEY) or "{}")
    units = []
    for unit in UNITS:
        s = state.get("scores", {}).get(unit.name)
        if s:
            got = [v[0] for v in s["cases"].values()]
            units.append(
                {"unit": unit.name, "passed": got.count("pass"), "tested": len(got)}
                | {"misled": got.count("misled"), "ts": s["ts"]}
                | {"advice": store.kv_get(f"advice:{unit.name}") or ""}
            )
    t = state.get("trial")
    trying = {"unit": t["unit"], "advice": t["advice"], "left": len(t["todo"])} if t else None
    return {"units": units, "trying": trying, "done": state.get("done", [])[::-1]}
