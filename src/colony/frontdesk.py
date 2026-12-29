"""The front desk: any request, in plain words, to the teams that can do it.

    plan     which teams, in what order, and what of it nobody here can do
    do       each team does its part, and sees what the ones before it handed in. What is
             finished is kept, so a second attempt doesn't do it again. A team brings in helpers
             when its part is a large one (`crew`)
    check    someone who did none of it compares the results with the request

Each request belongs to a chat, and knows what was said there before (`chats`). Small talk and
questions about the chat itself get an answer right here, without a team.

It says what was not done as plainly as what was. A new team is one entry in the `teams` it is
given: what the team can do, and a function that does it.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from colony import chats
from colony.crew import Crew, Handed, progress, split, together
from colony.live import Live, Stopped
from colony.logs import EventLog
from colony.policy import Action, check_action
from colony.progress import expected, paused
from colony.schemas import Result, Role, TaskSpec
from colony.store import Store, TaskRecord
from colony.studio.desk import Desk, form, listed, text

LONGEST = 4000  # characters in a request
PARTS = 12  # in a plan. Those next to each other for a team that can grow become one step
SHOWN = 4000  # characters of a result in the answer; a longer one also comes as a file
PASSED_ON = 2500  # characters of earlier results the next team gets to see
# After a crash or a restart, a request is picked up again once this long without a heartbeat.
LEASE_S = 60
HEARTBEAT_S = 10.0
LOOK_S = 0.3  # how often the page gets news of a request, and a stop reaches those at work
LANES = 2  # requests at once, from different chats. More would only wait for the graphics card
ABOUT = "You work at the front desk of a company of AI teams. People ask for anything."

NOBODY = "nobody"
SELF = "front_desk"  # answers on the spot, as if it were a team
OURS = "colony"  # plans changes to Colony itself: they are built later, so no answer is final
# Messages of nothing but these ask for nothing. The planner once found work for the code team in
# "Hi there!", and nobody for "Great, thank you!".
PLEASANTRIES = frozenset(
    [
        "hi",
        "hello",
        "hey",
        "hiya",
        "yo",
        "there",
        "good",
        "morning",
        "afternoon",
        "evening",
        "night",
        "bye",
        "goodbye",
        "thanks",
        "thank",
        "thx",
        "you",
        "ty",
        "so",
        "very",
        "much",
        "a",
        "lot",
        "great",
        "nice",
        "cool",
        "awesome",
        "perfect",
        "lovely",
        "wonderful",
        "amazing",
        "ok",
        "okay",
        "well",
        "done",
    ]
)
_PLAN = """{earlier}The request:
{request}

The teams:
{teams}

List the parts of the request, in the order they must happen. Most requests have one part:
several questions about one thing are one part, and so is a comparison. Two pictures are two
parts, and so are a look-up and what is made from it. For each:
- part: that part, in the requester's words
- team: who does it, or nobody if it is outside every team's description. A team that could only
  give advice on it, or do a small piece of it, doesn't do it
- ask: what the team has to do, with sizes, numbers and names as they were given
Don't add work nobody asked for, and don't repeat the team's description."""
_REFERS = """
- refers: true if the request can't be understood without the conversation, as in "make it blue",
  "another one" or "what did you say?". False if it stands on its own, also when it is alike"""

# Choosing among all teams, the planner gave 23 of 40 wishes for Colony to nobody, such as "I want
# the globe to spin when somebody touches it". Asked only this, it is right about all of
# them. "Forget the rest" keeps a mouse to buy from going along with a wall to paint, unsaid. Still
# wrong: "play a soft sound when an agent finishes" is turned down, and "a video of agents" is not.
_OURS = """Colony is the app that this was typed into. One of its teams {does}.

Someone wrote:
{request}

Look at only this part of it, and forget the rest:
{part}

- about: what is different when this part is done, and where that is
- colony: true if that is in Colony itself, on its floor, in its dashboard or in what its agents do.
  False if it is anywhere else: the real world, their computer, or something of their own, and
  false if they want to be given a thing, such as a sound, a file or a text"""

# The part comes last: before the request, the code team turned its part down for what others do.
_PART = """Someone asked for this, and several teams share the work:
{request}

Your team does only this part of it:
{ask}"""

_CHECK = """You check finished work for the person who asked for it. You did none of it.

They asked:
{request}

They get:
{results}

Is everything they asked for there, and is it what they meant? Don't ask for more than they did.
met: true or false. missing: what is missing or wrong, in one or two sentences, or ""."""


def _nothing(part: str) -> bool:
    """The planner now and then lists what nobody has to do: nothing."""
    return part.strip(" .").lower() in ("", "nothing", "none", "n/a")


def my_part(part: str, request: str) -> str:
    """What one team hears. With one team, the request itself: nothing gets lost in the telling."""
    return _PART.format(ask=part, request=request) if part else request


Status = Literal["done", "planned", "partly", "not done", "stopped"]


@dataclass(frozen=True)
class Team:
    does: str
    work: Callable[[str, Path], Handed]  # (the assignment, a folder for files)
    crew: Crew | None = None  # how it grows for a large assignment, if it can


@dataclass
class Answer:
    request: str
    status: Status = "not done"
    missing: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)  # team, ask, ok, said, files
    activity: list[dict[str, Any]] = field(default_factory=list)  # ts, text: how it went
    seconds: float = 0
    tokens: int = 0
    alone: bool = False  # nothing was said before it, so the same words mean the same again
    reused: str = ""  # the request whose answer this is

    def text(self) -> str:
        return chats.in_text(asdict(self))


def ask(
    store: Store,
    log: EventLog,
    request: str,
    after: str | None = None,
    chat: str | None = None,
    again: str | None = None,
) -> str:
    """Hand in a request; the id is how to find its answer. It goes on with a chat, or with the
    one that `after`, an earlier request, is in; else it starts one. `again`: the request in that
    chat to do once more, as if it were new."""
    request = request.strip()
    if not 2 <= len(request) <= LONGEST:  # "hi"
        raise ValueError(f"a request is 2 to {LONGEST} characters long")
    if after:
        rec = store.get(after)
        if rec is None or rec.chat_id is None:
            raise ValueError("there is no request to follow up on")
        chat = rec.chat_id
    if chat and store.chat_get(chat) is None:
        raise ValueError("there is no such chat")
    if again and ((rec := store.get(again)) is None or rec.chat_id != chat):
        raise ValueError("that request isn't in this chat")
    if chat is None:
        chat = store.chat_new(chats.title_of(request))
    title = f"request: {' '.join(request.split())[:150]}"
    task = TaskSpec(
        role=Role.FRONT_DESK, title=title, instructions=request, max_attempts=2, parent_id=after,
        timeout_s=LEASE_S,
        inputs={"again": again} if again else {},
    )  # fmt: skip
    store.enqueue(task, chat)
    log.emit("request.received", agent="front_desk", task_id=task.id, request=request[:300])
    return task.id


def _key(task_id: str) -> str:
    return f"request:{task_id}"


def stop(store: Store, log: EventLog, task_id: str) -> bool:
    """End a request now. What is finished stays."""
    rec = store.get(task_id)
    if rec is None or rec.spec.role is not Role.FRONT_DESK:
        return False
    kept = json.loads(store.kv_get(_key(task_id)) or "{}")
    now = json.loads(store.kv_get(chats.LIVE + task_id) or "{}")
    out = Answer(rec.spec.instructions, "stopped", steps=kept.get("finished", []))
    out.activity, out.tokens = now.get("steps", []), now.get("tokens", 0)
    out.seconds = round(store.clock() - now["began"], 1) if now else 0
    if not store.end(task_id, _result(task_id, out)):
        return False  # it was just answered
    store.kv_drop(_key(task_id))
    store.kv_drop(chats.LIVE + task_id)
    log.emit("request.stopped", agent="front_desk", task_id=task_id)
    return True


def _result(task_id: str, answer: Answer) -> Result:
    output = json.dumps(asdict(answer))
    return Result(task_id=task_id, ok=answer.status in ("done", "planned"), output=output)


@dataclass
class FrontDesk:
    store: Store
    desk: Desk
    teams: Mapping[str, Team]
    folder: Path  # each request gets one of its own in here
    worker_id: str = "front-desk"
    advice: Callable[[str], str] = lambda _: ""  # what the coach found to help each agent here
    stop: threading.Event = field(default_factory=threading.Event)
    live: Live = field(default_factory=Live)  # the model client and the log report to it
    warm: Callable[[], None] = lambda: None  # loads the model, if that is all right now
    _warmed: float = field(default_factory=time.time)

    def run_once(self) -> str | None:
        """Answers the next request and returns its id, or None when there is none."""
        task = self.store.claim(Role.FRONT_DESK, self.worker_id)
        if task is None:
            return None
        rec = self.store.get(task.id)
        assert rec is not None
        self.live.start()
        done = threading.Event()
        beat = threading.Thread(target=self._beat, args=(task.id, done), daemon=True)
        beat.start()
        # everyone here works on this one request until it is answered, helpers too
        self.desk.log.fields["request_id"] = task.id
        try:
            answer = self._answer(rec)
        except Stopped:
            return task.id  # whoever stopped it has said so
        except Exception as e:
            self.store.fail(task.id, self.worker_id, repr(e))
            self.desk.log.emit(
                "request.error", level="error", agent="front_desk", task_id=task.id, error=repr(e)
            )
            return task.id
        finally:
            done.set()
            beat.join()
            self.store.kv_drop(chats.LIVE + task.id)
            self.desk.log.fields.pop("request_id", None)
        if not self.store.complete(task.id, self.worker_id, _result(task.id, answer)):
            return task.id  # stopped at the last moment
        self.store.kv_drop(_key(task.id))  # the answer has it all
        self.desk.log.emit(
            "request.answered",
            level="info" if answer.status in ("done", "planned") else "warn",
            agent="front_desk",
            task_id=task.id,
            status=answer.status,
            teams=[s["team"] for s in answer.steps],
            missing=answer.missing,
            reused=answer.reused,
        )
        return task.id

    def _answer(self, rec: TaskRecord) -> Answer:
        folder = folder_for(self.folder, rec.id)
        earlier = chats.context(self.store, rec)
        if not earlier and (same := chats.same_before(self.store, rec)):
            assert same.result is not None
            answer = Answer(**json.loads(same.result.output))
            chats.hand_over(folder_for(self.folder, same.id), folder)
            answer.reused, answer.activity = answer.reused or same.id, []
            answer.seconds, answer.tokens = 0, 0
            return answer
        answer = self.handle(rec.spec.instructions, folder, _key(rec.id), earlier)
        # a greeting may well get another one the next time
        answer.alone = not earlier and any(s["team"] != SELF for s in answer.steps)
        answer.activity, answer.tokens = list(self.live.steps), self.live.tokens
        answer.seconds = round(self.store.clock() - self.live.began, 1)
        return answer

    def _beat(self, task_id: str, done: threading.Event) -> None:
        """Keeps the request ours, tells the page how it goes, and hears when it is stopped."""
        looks = 0
        while not done.wait(LOOK_S):
            looks += 1
            if not self.store.holds(task_id, self.worker_id):
                self.live.stopped.set()
                return
            if news := self.live.news():
                self.store.kv_set(chats.LIVE + task_id, json.dumps(news))
            if looks % int(HEARTBEAT_S / LOOK_S) == 0:
                self.store.heartbeat(task_id, self.worker_id)

    def run_forever(self, idle_s: float = 0.5) -> None:
        while not self.stop.is_set():
            done = None if paused(self.store) else self.run_once()
            if done is None:
                self._get_ready()
                self.stop.wait(idle_s)
            elif (rec := self.store.get(done)) and rec.chat_id and not paused(self.store):
                self._tidy(rec.chat_id)

    def _tidy(self, chat_id: str) -> None:
        """After the answer, so nobody waits for it."""
        self.live.start()
        try:
            chats.sum_up(self.store, self.desk, chat_id)
        except Exception as e:  # the chat works without it
            self.desk.log.emit("chat.error", level="warn", agent="front_desk", error=repr(e))

    def _get_ready(self) -> None:
        asked = expected(self.store)
        if asked is None or asked <= self._warmed:
            return
        self._warmed = asked
        counts = self.store.counts()
        # a job at work may need the memory for another model
        if not counts["queued"] + counts["running"]:
            try:
                self.warm()
            except Exception as e:  # then the request itself loads it, or says what is wrong
                self.desk.log.emit("desk.cold", level="warn", agent="front_desk", error=repr(e))

    # --- one request ----------------------------------------------------------------------------

    def handle(self, request: str, folder: Path, key: str = "", earlier: str = "") -> Answer:
        """`key`: where to keep the plan and what is finished, so that a second attempt goes on
        from there and the dashboard can show it."""
        check_action(Role.FRONT_DESK, Action.ASSIGN_TASKS)
        kept = json.loads(self.store.kv_get(key) or "{}") if key else {}
        if not kept:
            steps, cannot, refers = self.plan(request, earlier)
            kept = {"steps": steps, "cannot": cannot, "finished": [], "refers": refers}
            self._keep(key, kept)
            names = [t.replace(SELF, "answer right away") for t, _ in steps]
            plan = ", then ".join(names) or "no team can do this"
            self.desk.log.emit("request.planned", agent="front_desk", plan=plan)
        steps, cannot, finished = kept["steps"], kept["cannot"], kept["finished"]
        if not kept.get("refers", True):  # what it isn't about would only lead them astray
            earlier = ""
        for n, (team, assignment) in enumerate(steps[len(finished) :], len(finished) + 1):
            before = "\n\n".join(s["said"] for s in finished if s["ok"])[:PASSED_ON]
            # with one team, the request itself: nothing gets lost in the telling
            told = earlier + my_part(assignment if len(steps) > 1 or cannot else "", request)
            told += f"\n\nHanded in by earlier steps:\n{before}" if before else ""
            if team != SELF:
                self.desk.log.emit("request.step", agent="front_desk", team=team, step=n)
            got = self._work(team, told, folder / str(n), key, kept)
            files = [f.relative_to(folder).as_posix() for f in got.files]
            finished.append(
                {"team": team, "ask": assignment, "ok": got.ok, "said": got.said[:SHOWN]}
                | {"files": files}
            )
            kept["crew"] = {}
            self._keep(key, kept)
        out = Answer(request, steps=finished)
        left = f"Nobody here can do this: {cannot}." if cannot else ""
        failed = [s for s in finished if not s["ok"]]
        if not steps or len(failed) == len(steps):
            out.missing = left or ("" if steps else "No team here can do this.")
            return out
        if failed or cannot:
            out.status = "partly"
            out.missing = left
            return out
        if [team for team, _ in steps] == [SELF]:
            out.status = "done"  # small talk needs no second opinion
            return out
        if any(team == OURS for team, _ in steps):
            out.status = "planned"  # there is nothing to compare with the request yet
            return out
        self.desk.log.emit("request.checking", agent="quality")
        met, out.missing = self.check(earlier + request, out)
        out.status = "done" if met else "partly"
        return out

    def _work(self, name: str, told: str, folder: Path, key: str, kept: dict[str, Any]) -> Handed:
        team = self.teams[name]
        if team.crew is None:
            got = team.work(told, folder)
        else:
            crew = kept.setdefault("crew", {})
            if not crew:
                crew |= split(self.told("leads"), name, team.crew, told)
                self._keep(key, kept)
            got = together(
                self.desk, name, team.crew, team.work, told, folder, crew,
                lambda: self._keep(key, kept),
            )  # fmt: skip
        if len(got.said) <= SHOWN:
            return got
        folder.mkdir(parents=True, exist_ok=True)
        whole = folder / "all.txt"
        whole.write_text(got.said, "utf-8")
        return Handed(got.ok, got.said, (whole, *got.files))

    def _keep(self, key: str, kept: dict[str, Any]) -> None:
        if key:
            self.store.kv_set(key, json.dumps(kept))

    def told(self, agent: str) -> Desk:
        return replace(self.desk, advice=self.advice(agent))

    def _only_talk(self, request: str) -> bool:
        words = re.findall(r"[^\W_]+", request.lower())
        return SELF in self.teams and bool(words) and PLEASANTRIES.issuperset(words)

    def plan(self, request: str, earlier: str = "") -> tuple[list[tuple[str, str]], str, bool]:
        """Who does what, what nobody can, and whether they need `earlier` for it. Each part has
        one owner, so none is both given to a team and turned down, or forgotten."""
        if self._only_talk(request):
            return [(SELF, request)], "", True
        teams = "\n".join(f"- {name}: {t.does}" for name, t in self.teams.items())
        owner = {"type": "string", "enum": [*self.teams, NOBODY]}
        part = form({"part": text(300), "team": owner, "ask": text(1500)})
        prompt = _PLAN.format(request=request, teams=teams, earlier=earlier)
        parts = {"parts": listed(part, 1, PARTS)}
        if earlier:
            prompt += _REFERS
            parts = {"refers": {"type": "boolean"}, **parts}
        fields = form(parts)
        said = self.told("front_desk").ask("front_desk", prompt, fields, 4000)
        if said is None:
            return [], "The plan for this was cut off. Try a shorter request.", True
        # The team gets the requester's words. "ask" is only there to think with: without it more
        # parts went to the wrong team, and passed on, "an object or a repeating tile of a castle",
        # copied from the art team's description, got a castle delivered as a stone pattern.
        steps: list[tuple[str, str]] = []
        turned_down: list[str] = []
        for p in said["parts"]:
            name, words, late = p["team"], p["part"], False
            if name == NOBODY:
                if _nothing(words):
                    continue
                if not (late := self._ours(earlier + request, words)):
                    turned_down.append(words.strip(" ."))
                    continue
                name = OURS
            same = bool(steps) and steps[-1][0] == name
            if same and (late or name == SELF or self.teams[name].crew):
                if words not in steps[-1][1]:  # it may quote the same sentence for each part
                    steps[-1] = (name, f"{steps[-1][1]}\n{words}")
            else:
                steps.append((name, words))
        cannot = "; ".join(turned_down)
        talk = any(team == SELF for team, _ in steps)
        return steps, cannot, talk or bool(said.get("refers", True))

    def _ours(self, request: str, part: str) -> bool:
        """A second look at what is about to be turned down: is it a wish for Colony itself?"""
        if OURS not in self.teams:
            return False
        prompt = _OURS.format(does=self.teams[OURS].does, request=request, part=part)
        fields = form({"about": text(200), "colony": {"type": "boolean"}})
        said = self.desk.ask("front_desk", prompt, fields, 300)
        return bool(said and said["colony"])

    def check(self, request: str, out: Answer) -> tuple[bool, str]:
        results = "\n\n".join(
            f"From the {s['team']} team:\n{s['said']}\nFiles: {s['files'] or 'none'}"
            for s in out.steps
        )
        fields = form({"missing": text(400), "met": {"type": "boolean"}})
        prompt = _CHECK.format(request=request, results=results)
        said = self.told("quality").ask("quality", prompt, fields, 500)
        if said is None:
            return False, "The final check didn't finish, so look at it yourself."
        return bool(said["met"]), "" if said["met"] else said["missing"].strip()


def serve(fronts: Sequence[FrontDesk], closing: threading.Event) -> None:
    """Keep the desk open, each lane on a thread of its own, until it is closing. When one crashes,
    all stop: `colony up` starts a program again, not a part of one."""
    crashed: list[BaseException] = []

    def run(front: FrontDesk) -> None:
        try:
            front.run_forever()
        except BaseException as e:
            crashed.append(e)
            closing.set()

    for f in fronts:
        f.stop = closing
    lanes = [threading.Thread(target=run, args=(f,), daemon=True) for f in fronts]
    for lane in lanes:
        lane.start()
    while any(lane.is_alive() for lane in lanes):
        for lane in lanes:
            lane.join(0.5)  # not for good: Ctrl+C has to get through
    if crashed:
        raise crashed[0]


# --- for the dashboard --------------------------------------------------------------------------


def recent(store: Store, most: int = 20, having: str = "") -> list[dict[str, object]]:
    """The latest requests with their answers, newest first. Only those with `having` in the
    answer: the floor's frames went empty when 20 others had been asked since the last drawing."""
    out: list[dict[str, object]] = []
    for r in store.latest(Role.FRONT_DESK, most, having):
        answer = json.loads(r.result.output) if r.result else None
        out.append(
            {"id": r.id, "request": r.spec.instructions, "state": r.status.value}
            | {"ts": r.updated_at, "answer": answer, "error": r.error, "after": r.spec.parent_id}
            | {"progress": step_states(store, r.id) if answer is None else []}
        )
    return out


def step_states(store: Store, task_id: str) -> list[dict[str, str]]:
    """Each step of a request that isn't answered yet, and how far it is."""
    kept = json.loads(store.kv_get(_key(task_id)) or "{}")
    finished = kept.get("finished", [])
    return [
        {"team": team, "ask": assignment}
        | {"state": ("done" if finished[i]["ok"] else "not done") if i < len(finished) else ""}
        | {"crew": progress(kept.get("crew", {})) if i == len(finished) else ""}
        for i, (team, assignment) in enumerate(kept.get("steps", []))
    ]


def folder_for(requests: Path, task_id: str) -> Path:
    """Where a request's files go. Short, as Windows refuses paths over 260 characters."""
    return requests / task_id[:12]


def delivered(store: Store, folder: Path, task_id: str, name: str) -> Path | None:
    """A file of an answer. Only what a team handed in, whatever `name` says."""
    rec = store.get(task_id)
    if rec is None or rec.spec.role is not Role.FRONT_DESK or rec.result is None:
        return None
    files = [f for s in json.loads(rec.result.output)["steps"] for f in s["files"]]
    path = folder_for(folder, rec.id) / name
    return path if name in files and path.is_file() else None
