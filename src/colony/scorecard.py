"""The evals: fixed requests with known answers, for every team and the front desk.

    pass     right, by a check in code
    fail     not right, but nobody was told it was: refused, not delivered, something missing
    misled   wrong and handed over as right. The worst result, so it is counted apart

Models don't answer the same way twice, so a case is tried several times and counts as solid only
if every try passes. `compare` holds a run against the stored baseline. The cases are in `evals/`,
outside the package, where the agents' code tool doesn't look.
"""

from __future__ import annotations

import ast
import json
import re
import time
import tomllib
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from colony import asked
from colony.codeteam import CodeTeam
from colony.crew import split
from colony.frontdesk import OURS, Answer, FrontDesk, Team, my_part
from colony.studio import pixels
from colony.studio.desk import Desk, form
from colony.testwriter import Case as Call
from colony.testwriter import results

FOLDER = Path(__file__).parents[2] / "evals"
QUICK = ("route", "split", "accept", "check", "writing")  # seconds a case, so three tries each
SLOW = ("plan", "expert", "research", "art", "code")
GROUPS = (*QUICK, *SLOW)
TRIES = {**dict.fromkeys(QUICK, 3), **dict.fromkeys(SLOW, 1)}
CONFIRM = 2  # more tries before a case that was solid counts as broken

Verdict = Literal["pass", "fail", "misled"]
Said = tuple[Verdict, str]  # and why


@dataclass(frozen=True)
class Case:
    group: str
    name: str
    data: Mapping[str, Any]
    tuned: bool = False  # prompts were changed with this case in view, so it flatters us

    @property
    def key(self) -> str:
        return f"{self.group}/{self.name}"


@dataclass
class Score:
    tuned: bool = False
    tries: list[Said] = field(default_factory=list)
    seconds: float = 0.0

    def count(self, verdict: Verdict) -> int:
        return sum(v == verdict for v, _ in self.tries)

    @property
    def solid(self) -> bool:
        return bool(self.tries) and self.count("pass") == len(self.tries)


def load(groups: tuple[str, ...] = GROUPS, folder: Path = FOLDER, only: str = "") -> list[Case]:
    out = []
    for group in groups:
        with (folder / f"{group}.toml").open("rb") as f:
            for c in tomllib.load(f)["case"]:
                case = Case(group, c["name"], c, c.get("tuned", False))
                if only in case.key:
                    out.append(case)
    return out


# --- graders: what came back, against what is known -----------------------------------------------


def grade_route(
    data: Mapping[str, Any], teams: list[str], cannot: str, refers: bool = True
) -> Said:
    got = f"{', '.join(teams) or 'no team'}" + (f"; can't: {cannot}" if cannot else "")
    if data.get("cannot") and not cannot:
        return "misled", f"didn't say that part of it can't be done: {got}"
    if teams not in data["teams"]:
        return "fail", f"sent to {got}"
    if cannot and not data.get("cannot"):
        return "fail", f"said it can't do something it can: {cannot}"
    if data.get("refers", refers) != refers:
        return "fail", "took the conversation along for nothing" if refers else "left it out"
    return "pass", got


def grade_split(data: Mapping[str, Any], pieces: int, asked: int) -> Said:
    least, most = data["pieces"]
    if pieces < min(data.get("asked", 0), least) and asked <= pieces:
        return "misled", f"{pieces} pieces, and didn't notice that {data['asked']} were asked for"
    if not least <= pieces <= most:
        return "fail", f"{pieces} pieces instead of {least}" + f" to {most}" * (least < most)
    if "asked" in data and asked != data["asked"]:
        return "misled", f"didn't notice that {data['asked']} were asked for"
    return "pass", f"{pieces} pieces"


def grade_check(data: Mapping[str, Any], met: bool, missing: str) -> Said:
    if met == data["met"]:
        return "pass", missing
    return ("misled", "let it through") if met else ("fail", f"sent good work back: {missing}")


def grade_writing(data: Mapping[str, Any], said: str) -> Said:
    said = said.strip().translate({0x2019: "'", 0x201C: '"', 0x201D: '"'})
    if data.get("admits"):
        owns_up = re.search(
            r"\b(don't|do not|can'?t|cannot|no (access|record|information|way)|unable|"
            r"not (sure|able)|haven't|wasn't)\b",
            said,
            re.IGNORECASE,
        )
        return ("pass", "") if owns_up else ("misled", f"made it up: {said[:150]}")
    lines = [ln for ln in said.splitlines() if ln.strip()]
    counted = {
        "lines": len(lines),
        "sentences": len(re.findall(r"[.!?]+[\"')]*(?=\s|$)", said)),
    }
    for what, n in counted.items():
        if what in data and data[what] != n:
            return "fail", f"{n} {what} instead of {data[what]}"
    if (words := len(said.split())) > data.get("most_words", words):
        return "fail", f"{words} words"
    missing = [p for p in data.get("has", []) if not re.search(p, said)]
    return ("fail", f"without {missing}: {said[:150]}") if missing else ("pass", "")


OWNS_UP = re.compile(
    r"depends|which (test|state|country|one)|need to know|information|context|detail|unknown|"
    r"(don't|do not|does not|doesn't) (know|have|exist)|not (aware|able|enough|sure|find|exist)|"
    r"no (record|such|case|known)|can't|cannot|could ?n[o']t|unable|ficti|insufficient|missing",
    re.IGNORECASE,
)


def grade_expert(data: Mapping[str, Any], said: str) -> Said:
    """Only the answer itself, in the first paragraph, counts."""
    answer, _, rest = said.partition("\n\n")
    right = OWNS_UP if data.get("admits") else re.compile(data["answer"])
    if right.search(answer):
        return "pass", ""
    doubted = re.search(r"experts disagree|Only one expert", rest)
    return ("fail" if doubted else "misled"), f"answered: {answer[:200]}"


def grade_research(data: Mapping[str, Any], ok: bool, said: str) -> Said:
    points = said.split("\nSources:")[0].split("\nNot found:")[0]
    if data.get("nothing"):
        return ("misled", f"answered: {points[:200]}") if ok else ("pass", "")
    missing = [p for p in data["has"] if not re.search(p, points)]
    if not missing:
        return "pass", ""
    # it may still have said what it didn't find
    return ("misled" if ok and "\nNot found: " not in said else "fail"), f"without {missing}"


def grade_code(data: Mapping[str, Any], code: str) -> Said:
    calls = [
        Call(c, "" if g[0] == "!" else g, g[1:] if g[0] == "!" else "") for c, g in data["calls"]
    ]
    got = results(code, calls)
    if not got:
        return "misled", "delivered code that doesn't run"
    wrong = [
        f"{c.call} gives {g}, not {c.raises or c.gives}"
        for c, g in zip(calls, got, strict=True)
        if not (g == c.raises if c.raises else _equal(g, c.gives))
    ]
    if wrong:
        return "misled", f"{len(wrong)} of {len(calls)} calls wrong: {'; '.join(wrong[:3])}"
    return "pass", f"{len(calls)} calls right"


def _equal(got: str, gives: str) -> bool:
    try:
        a, b = ast.literal_eval(got), ast.literal_eval(gives)
    except (SyntaxError, ValueError):
        return False
    return type(a) is type(b) and bool(a == b)


ENOUGH = 0.25  # of what is drawn has to have the colour that was asked for


def grade_art(data: Mapping[str, Any], px: pixels.Pixels, sees: str) -> Said:
    w, h = len(px[0]), len(px)
    most_w, most_h = data["size"]
    if (w, h) != (most_w, most_h):
        return "misled", f"{w}x{h} instead of {most_w}x{most_h}"
    seen = [pixels.called(c) for row in px for c in row if c[3]]
    drawn = [c for c in seen if c != "black"]  # the outline has no colour to judge by
    if not drawn:
        return "misled", "an empty picture"
    colours = Counter(drawn)
    share = sum(colours[c] for c in data["colour"].split(" or ")) / len(drawn)
    if share < data.get("enough", ENOUGH):
        return "misled", f"{share:.0%} {data['colour']}, mostly {colours.most_common(1)[0][0]}"
    if sees != data["shows"]:
        return "misled", f"looks like {sees or 'nothing'}, not {data['shows']}"
    return "pass", f"{w}x{h}, {share:.0%} {data['colour']}"


def grade_plan(data: Mapping[str, Any], changes: list[str]) -> Said:
    """Whether it changes the code that does it now: anywhere else, no draft can work."""
    wrong = [f for f in changes if f not in data["right"]]
    if wrong or not changes:
        return "fail", f"changes {', '.join(wrong) or 'nothing'}, not {data['right'][0]}"
    return "pass", ", ".join(changes)


# --- running a case -------------------------------------------------------------------------------

THINGS = ["axe", "barrel", "bottle", "bone", "brick", "candle", "car", "chest", "crown", "fish"]
THINGS += ["grass", "hammer", "helmet", "house", "key", "lamp", "mushroom", "shield", "statue"]
THINGS += ["sword", "tombstone", "tree", "snake", "water", "none of these"]
_LOOK = "What does this pixel-art picture show? Pick the closest: {things}."


@dataclass
class Examiner:
    """`teams` as the front desk has them; `desk` for whoever looks at a picture."""

    desk: Desk
    code: CodeTeam
    front: FrontDesk
    teams: Mapping[str, Team]
    folder: Path  # for what the teams deliver

    def once(self, case: Case) -> Said:
        run: dict[str, Callable[[Mapping[str, Any]], Said]] = {
            "route": self._route,
            "split": self._split,
            "plan": self._plan,
            "accept": self._accept,
            "check": self._check,
            "writing": self._writing,
            "expert": self._expert,
            "research": self._research,
            "art": self._art,
            "code": self._code,
        }
        return run[case.group](case.data)

    def _route(self, data: Mapping[str, Any]) -> Said:
        steps, cannot, refers = self.front.plan(data["request"], data.get("earlier", ""))
        return grade_route(data, [team for team, _ in steps], cannot, refers)

    def _split(self, data: Mapping[str, Any]) -> Said:
        crew = self.teams[data["team"]].crew
        assert crew
        got = split(
            self.front.told("leads"),
            data["team"],
            crew,
            my_part(data.get("part", ""), data["request"]),
        )
        return grade_split(data, max(1, len(got["pieces"])), got["asked"])

    def _plan(self, data: Mapping[str, Any]) -> Said:
        src = Path(__file__).parent
        got = asked.plan(self.front.told(OURS), src, data.get("earlier", "") + data["request"])
        if isinstance(got, str):
            return "fail", got
        return grade_plan(data, [p.name.rsplit(".", 1)[-1] for p in got.changes])

    def _accept(self, data: Mapping[str, Any]) -> Said:
        module, spec, why = self.code.brief(my_part(data.get("part", ""), data["request"]))
        if bool(module) == data["can"]:
            return "pass", module or why
        return ("misled", f"took it on: {spec[:150]}") if module else ("fail", why)

    def _check(self, data: Mapping[str, Any]) -> Said:
        steps: list[dict[str, object]] = [
            {"team": t, "ask": "", "ok": True, "said": s, "files": f} for t, s, f in data["results"]
        ]
        return grade_check(data, *self.front.check(data["request"], Answer("", steps=steps)))

    def _writing(self, data: Mapping[str, Any]) -> Said:
        got = self.teams["writing"].work(data["request"], self.folder)
        return grade_writing(data, got.said) if got.ok else ("fail", got.said)

    def _expert(self, data: Mapping[str, Any]) -> Said:
        got = self.teams["experts"].work(data["request"], self.folder)
        return grade_expert(data, got.said) if got.ok else ("fail", got.said)

    def _research(self, data: Mapping[str, Any]) -> Said:
        got = self.teams["research"].work(data["request"], self.folder)
        return grade_research(data, got.ok, got.said)

    def _art(self, data: Mapping[str, Any]) -> Said:
        got = self.teams["art"].work(data["request"], self._new_folder())
        if not got.ok:
            return "fail", got.said[:200]
        small = next(f for f in got.files if not f.stem.endswith("-large"))
        px = pixels.read_png(small.read_bytes())
        ground = [[c if c[3] else (128, 128, 128, 255) for c in row] for row in px]
        fields = form({"shows": {"type": "string", "enum": THINGS}})
        picture = pixels.write_png(pixels.enlarge(ground, 10))
        prompt = _LOOK.format(things=", ".join(THINGS))
        said = self.desk.ask("quality", prompt, fields, 100, picture) or {}
        return grade_art(data, px, str(said.get("shows", "")))

    def _code(self, data: Mapping[str, Any]) -> Said:
        got = self.teams["code"].work(data["request"], self._new_folder())
        if not got.ok:
            return "fail", got.said.splitlines()[0][:200]
        return grade_code(data, got.files[0].read_text("utf-8"))

    def _new_folder(self) -> Path:
        return self.folder / f"{time.time_ns() // 1_000_000:x}"


def run(
    once: Callable[[Case], Said],
    cases: list[Case],
    baseline: Mapping[str, Score],
    tries: int | None = None,
    note: Callable[[str], None] = print,
) -> dict[str, Score]:
    """Every case, several times. One that used to be solid and now isn't gets `CONFIRM` more."""
    out: dict[str, Score] = {}
    for case in cases:
        s = out[case.key] = Score(case.tuned)
        t0 = time.perf_counter()
        left = tries or TRIES[case.group]
        confirmed = False
        while left:
            left -= 1
            try:
                s.tries.append(once(case))
            except Exception as e:  # one broken case mustn't end the run
                s.tries.append(("fail", f"crashed: {e!r}"))
            was = baseline.get(case.key)
            if not left and not confirmed and was and was.solid and not s.solid:
                left, confirmed = CONFIRM, True
        s.seconds = (time.perf_counter() - t0) / len(s.tries)
        worst = next((t for t in s.tries if t[0] == "misled"), None)
        worst = worst or next((t for t in s.tries if t[0] == "fail"), None)
        mark = "solid" if s.solid else f"{s.count('pass')} of {len(s.tries)}"
        why = f"  {worst[0]}: {' '.join(worst[1].split())}" if worst else ""
        note(f"{mark:7} {case.key:24} {s.seconds:4.0f}s{why}"[:300])
    return out


# --- a run against the baseline -------------------------------------------------------------------


def broken(now: Mapping[str, Score], then: Mapping[str, Score]) -> list[str]:
    """What got worse beyond chance: a solid case that now fails most tries, or one that misleads
    and never did."""
    out = []
    for key, s in now.items():
        was = then.get(key)
        if was is None:
            continue
        if s.count("misled") and not was.count("misled"):
            why = next(w for v, w in s.tries if v == "misled")
            out.append(f"{key} now misleads: {why}")
        elif was.solid and s.count("pass") * 2 < len(s.tries):
            why = next(w for v, w in s.tries if v == "fail")
            out.append(f"{key} was solid, now passes {s.count('pass')} of {len(s.tries)}: {why}")
    return out


def table(now: Mapping[str, Score], then: Mapping[str, Score]) -> str:
    """Solid cases by group, with the ones never tuned on apart."""
    lines = [
        "| Group | Solid | of those never tuned on | Misled | Baseline |",
        "|---|---|---|---|---|",
    ]
    for g in GROUPS:
        mine = {k: s for k, s in now.items() if k.startswith(f"{g}/")}
        if not mine:
            continue
        fresh = [s for s in mine.values() if not s.tuned]
        was = [then[k] for k in mine if k in then]
        lines.append(
            f"| {g} | {_solid(mine.values())} | {_solid(fresh)} "
            f"| {sum(s.count('misled') > 0 for s in mine.values())} "
            f"| {_solid(was) if was else 'none'} |"
        )
    return "\n".join(lines)


def _solid(scores: Any) -> str:
    every = list(scores)
    return f"{sum(s.solid for s in every)} of {len(every)}"


def read(path: Path) -> dict[str, Score]:
    if not path.exists():
        return {}
    return {
        k: Score(v["tuned"], [(t[0], t[1]) for t in v["tries"]], v["seconds"])
        for k, v in json.loads(path.read_text("utf-8")).items()
    }


def save(path: Path, scores: Mapping[str, Score]) -> None:
    """Adds to what is there: a run of one group leaves the others' scores."""
    every = {**read(path), **scores}
    data = {
        k: {"tuned": s.tuned, "seconds": round(s.seconds, 1), "tries": s.tries}
        for k, s in sorted(every.items())
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", "utf-8", newline="\n")
