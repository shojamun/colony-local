"""The code team: a request in plain words in, a tested Python module out.

brief    the lead writes the spec: functions, rules, and what it had to assume
test     the test writer writes the cases, before any code exists (`testwriter`)
build    one version by another model than wrote the tests, so a pass means two agree. If it
         fails one, the tests' author tries too, and hears nothing of the first. Versions by both
         that fail a test alike prove the test wrong
repair   if neither will do: the usual job, with feedback, hints and retries (`pipeline`)
"""

from __future__ import annotations

import ast
import re
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from colony import testwriter
from colony.agents import JobSpec, run_tester
from colony.gpu import GpuGate
from colony.manager import Manager
from colony.pipeline import JobReport, Stage, run_job, run_managed_job
from colony.sandbox import ALLOWED_IMPORTS
from colony.store import Store
from colony.studio.desk import Desk, form, listed, text

LEAST_CASES = 5  # fewer prove too little to call it tested
WRITES = 2  # tries at a spec, and at the cases

_BRIEF = """You lead a team that writes small Python modules: functions that get values and return
values. They can compute, and use only these standard modules: {imports}.
They can't open files, use the web, show windows, ask the user things, or know the current time.

The request:
{want}

Write the spec the programmer and the tester will both work from, without seeing the request:
- module: a short lower-case name
- functions: each one's def line, with types, e.g. def area(w: float, h: float) -> float
- rules: what they do, one exact rule each, including what happens with empty, wrong and extreme
  input (name the exception, e.g. raises ValueError), and the form of what is returned. Two
  people must work out the same results from them. Keep to what was asked: no extra features
- assumed: what you had to decide because the request didn't say
- possible: yes if calling these functions gives all that was asked for. no if that would be only a
  part of it, such as working out new names when files must be renamed. Limits and wrong input
  are rules, no reason for a no
- why_not: if it isn't possible, why"""


@dataclass(frozen=True)
class Built:
    ok: bool
    said: str
    files: tuple[Path, ...] = ()


@dataclass
class CodeTeam:
    desk: Desk
    other: str  # who builds: not the model that writes the tests, as it makes other mistakes
    store: Store
    workspaces: Path
    gate: GpuGate | None = None

    def build(self, want: str, folder: Path) -> Built:
        module, spec, assumed = self.brief(want)
        if not module:
            return Built(False, assumed)
        cases = self._cases(module, spec)
        if len(cases) < LEAST_CASES:
            return Built(False, f"Not built: only {len(cases)} usable tests.\n{spec}")
        done, wrong = self._built(JobSpec(f"code: {module}", module, spec, "", 2048), cases)
        if done is None:
            return Built(False, f"Not built: no version passed the tests.\n{spec}")
        folder.mkdir(parents=True, exist_ok=True)
        names = (f"{module}.py", f"test_{module}.py")
        files = tuple(Path(shutil.copy(Path(done.workspace) / n, folder / n)) for n in names)
        said = [f"{module}.py passes {len(cases) - len(wrong)} tests. What it does:", spec]
        if assumed:
            said.append(f"Assumed: {assumed}")
        if done.model == self.desk.model:
            said.append(
                "One model wrote both this and its tests, so look it over before relying on it."
            )
        if wrong:
            doubts = "; ".join(f"{c.call} should be {c.raises or c.gives}" for c in wrong)
            said.append(f"Check these yourself. A test said, and the code does otherwise: {doubts}")
        return Built(True, "\n".join(said), files)

    def brief(self, want: str) -> tuple[str, str, str]:
        """(module, spec, what was assumed), or ("", "", why not)."""
        fields = {
            "module": text(40),
            "functions": listed(text(200), 1, 5),
            "rules": listed(text(400), 2, 12),
            "assumed": text(400),
            "possible": {"type": "string", "enum": ["yes", "no"]},
            "why_not": text(300),
        }
        prompt = _BRIEF.format(
            want=want, imports=", ".join(sorted(ALLOWED_IMPORTS - {"__future__"}))
        )
        why = "the spec was cut off"
        for _ in range(WRITES):
            said = self.desk.ask("squad_lead", prompt, form(fields), 2000)
            if said is None:
                continue
            if said["possible"] == "no":
                return "", "", f"Not something this team can do: {said['why_not'].strip()}"
            if not (why := _wrong(said)):
                spec = "\n".join([*said["functions"], *(f"- {r}" for r in said["rules"])])
                return said["module"], spec, said["assumed"].strip()
            prompt += f"\nYour last spec was refused: {why}."
        return "", "", f"Not built: {why}"

    def _cases(self, module: str, spec: str) -> list[testwriter.Case]:
        kept: dict[str, testwriter.Case] = {}
        for _ in range(WRITES):
            kept |= {c.call: c for c in testwriter.write(self.desk, module, spec)}
            if len(kept) >= LEAST_CASES:
                break
        return list(kept.values())

    def _built(
        self, job: JobSpec, cases: list[testwriter.Case]
    ) -> tuple[JobReport | None, list[testwriter.Case]]:
        """The job that worked, and the cases that didn't stand."""
        job = replace(job, tests=testwriter.render(job.module, cases))
        made: list[JobReport] = []
        # the tests' author goes second: it would pass what it misread itself
        for model in (self.other, self.desk.model):
            made.append(run_job(job, max_rounds=1, **self._tools(model)))
            if made[-1].stage is Stage.DONE:
                return made[-1], []
        done, wrong = self._settle(job, made, cases)
        if done:
            return done, wrong
        stand = [c for c in cases if c not in wrong]
        if len(stand) < LEAST_CASES:
            return None, wrong
        job = replace(job, tests=testwriter.render(job.module, stand))
        manager = Manager(self.store, self.desk.log, self.desk.client, self.other)
        run = run_managed_job(job, manager=manager, **self._tools(self.other))
        if run.final.stage is Stage.DONE:
            return run.final, wrong
        # what it still gets "wrong" after hearing of it may be the test
        return self._settle(job, [*made, *run.reports], cases)

    def _settle(
        self, job: JobSpec, made: list[JobReport], cases: list[testwriter.Case]
    ) -> tuple[JobReport | None, list[testwriter.Case]]:
        """Which tests the versions made so far prove wrong, and the version that passes the
        others, if one does."""
        have = [r for r in made if _file(r, job.module).exists()]
        code = [(r.model, _file(r, job.module).read_text("utf-8")) for r in have]
        wrong = testwriter.disproved(code, cases)
        dropped = [f"{c.call} -> {c.raises or c.gives}" for c in wrong]
        self.desk.log.emit("tests.settled", agent="tester", of=len(cases), dropped=dropped)
        stand = [c for c in cases if c not in wrong]
        if not wrong or len(stand) < LEAST_CASES:
            return None, wrong
        job = replace(job, tests=testwriter.render(job.module, stand))
        for r in sorted(have, key=lambda r: r.model == self.desk.model):
            if run_tester(job, Path(r.workspace)).ok:
                return r, wrong
        return None, wrong

    def _tools(self, model: str) -> dict[str, Any]:
        return {
            "client": self.desk.client,
            "model": model,
            "store": self.store,
            "log": self.desk.log,
            "workspaces": self.workspaces,
            "gate": self.gate,
        }


def _file(report: JobReport, module: str) -> Path:
    return Path(report.workspace) / f"{module}.py"


def _wrong(said: dict[str, Any]) -> str:
    """What a spec's form can get wrong."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", said["module"]):
        return "module is a lower-case Python name"
    for line in said["functions"]:
        try:
            body = ast.parse(line.strip().rstrip(":") + ": ...").body
        except SyntaxError:
            body = []
        if len(body) != 1 or not isinstance(body[0], ast.FunctionDef):
            return f"not a def line: {line}"
    return ""
