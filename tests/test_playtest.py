"""The floor runs without a browser, and a change that breaks it or does nothing is found out."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from functools import cache
from pathlib import Path

import pytest

from colony import page, playtest
from colony.policy import PolicyViolation, check_command, locked
from colony.schemas import Role

SRC = Path(page.__file__).parent
IDLE = "  if (partying(w, now) || now < w.idleUntil) return;\n"
WALKS = """  if (Math.random() < 0.3) {
    const f = pick(things.filter(t => t.prop === "frame"));
    goTo(w, [f.x, f.y]); w.wandering = true; w.idleUntil = now + 3 + w.path.length / SPEED;
    return;
  }
"""
COUNTS = "  if (at) at.n = (at.n + 1) % 100;"
SWAPS = """  const [tx, ty] = w.target;
  const at = things.find(t => t.prop === "frame" && t.x === tx && t.y === ty);
  if (at) at.n = (at.n + 1) % pictures.length;
"""
# past the last picture and back: two approved drafts counted to 10, however many there were
GAPS = """  const f = things.find(t => t.prop === "frame");
  if (now > 60 && f) f.n = now < 80 ? 9 : 1;
"""
needs_node = pytest.mark.skipif(not playtest.available(), reason="needs a node that can be locked")


@cache
def before() -> playtest.Played:
    return playtest.play(SRC, 2)


def edited(folder: Path, old: str, new: str, name: str = "world.js") -> None:
    shutil.copytree(SRC / page.STATIC, folder / page.STATIC)
    file = folder / page.STATIC / name
    text = file.read_text(encoding="utf-8")
    assert text.count(old) == 1
    file.write_text(text.replace(old, new), encoding="utf-8")


def changed(folder: Path, old: str, new: str) -> playtest.Played:
    edited(folder, old, new)
    return playtest.play(folder, 2)


@needs_node
def test_the_floor_runs_and_the_same_floor_is_the_same() -> None:
    was = before()
    playtest._play.cache_clear()
    assert was.errors == [] and was.agents > 5 and was.steps > 1000 and was.stops
    assert playtest.compare(playtest.play(SRC, 2), was) == {}
    assert '"prop":"frame"' in playtest.shapes(SRC) and "walkers[" in playtest.shapes(SRC)


@needs_node
def test_it_sees_an_agent_change_a_picture(tmp_path: Path) -> None:
    now = changed(tmp_path, IDLE, IDLE + SWAPS + WALKS)
    seen = playtest.compare(now, before())
    assert now.errors == [] and {playtest.STOPS, playtest.PICTURES, playtest.THINGS} <= set(seen)


@needs_node
def test_an_agent_can_be_sent_to_do_something_and_does_it_there(tmp_path: Path) -> None:
    """Every draft made this up anew: who is on the way, who has arrived, who was called home."""
    sent = """  if (Math.random() < 0.3) {
    const f = pick(things.filter(t => t.prop === "frame"));
    sendTo(w, now, [f.x, f.y], "tinker", 3, () => { f.n = (f.n + 1) % pictures.length; });
    return;
  }
"""
    last = "  if (w.then) { const then = w.then; w.then = null; then(); return; }\n"
    now = changed(tmp_path, last, last + sent)
    assert not now.errors and sum(now.pictures) > 5 and now.alone == 0
    assert now.stops["frame"] > 5  # not each time: who is beside it already needn't walk


@needs_node
def test_pictures_that_change_with_nobody_there_are_no_proof(tmp_path: Path) -> None:
    """An approved draft: agents were called home on the way, and the picture changed later."""
    alone = """  if (now > 30 && now % 20 < 0.2) {
    const f = things.find(t => t.prop === "frame");
    f.n = (f.n + 1) % pictures.length;
  }
"""
    edited(tmp_path, "function think(w, now) {", "function think(w, now) {\n" + alone)
    text = (tmp_path / page.STATIC / "world.js").read_text(encoding="utf-8")
    text = text.replace(IDLE, IDLE + WALKS.replace("0.3", "0.05"), 1)
    (tmp_path / page.STATIC / "world.js").write_text(text, encoding="utf-8")
    trial = playtest.Trial([playtest.PICTURES, playtest.STOPS])
    trial.run(tmp_path, SRC)
    assert "no agent was at a frame" in trial.wrong and not trial.proven


@needs_node
def test_one_change_is_enough_to_see_that_the_pictures_run_out(tmp_path: Path) -> None:
    """Two approved drafts counted on without end: hours later the frames would have been empty."""
    find = SWAPS.rsplit("\n", 2)[0]
    now = changed(tmp_path, IDLE, f"{IDLE}{find}\n{COUNTS}\n{WALKS}")
    assert "below pictures.length" in "; ".join(now.errors)


@needs_node
def test_walking_there_is_not_enough(tmp_path: Path) -> None:
    seen = playtest.compare(changed(tmp_path, IDLE, IDLE + WALKS), before())
    assert playtest.PICTURES not in seen
    assert any("frame" in x and '"target"' in x for x in seen[playtest.STOPS])  # to go on from


@needs_node
@pytest.mark.parametrize(
    ("line", "why"),
    [
        ('  w.things.find(t => t.type === "frame");\n', "reading 'find'"),  # once approved
        ("  for (const t of things) if (now > 60) t.n = t.n < 5 ? t.n + 1 : 0;\n", "flickers"),
        ("  for (const t of things) if (now > 60) t.n += 1;\n", "were empty"),
        (GAPS, "were empty"),
        ('  if (now > 60) w.a.activity = "swapping";\n', "forgotten on the way"),
        ('  fetch.constructor("return process")();\n', "Code generation from strings"),
        # what three drafts did that had passed: huge pictures, pink sparks, sparks nowhere
        ("  if (pictures[0]) g.drawImage(pictures[0].img, 99, 99);\n", "1024 pixels wide"),
        ('  g.fillStyle = col("gold");\n', "a colour that isn't there"),
        ("  g.fillRect(now.x * T, 9, 2, 2);\n", "a place that is not a number"),
        # what a click does: a card came up by itself, and the visitor said "warm!"
        ('  if (now > 60) use(things.find(t => t.prop === "frame"));\n', "it opens a window"),
        ('  if (now > 60) use(things.find(t => t.prop === "stove"));\n', "whoever looks on speaks"),
    ],
)
def test_a_change_that_breaks_the_floor_is_found(tmp_path: Path, line: str, why: str) -> None:
    first = "function think(w, now) {"
    assert why in "; ".join(changed(tmp_path, first, f"{first}\n{line}").errors)


@needs_node
def test_what_nothing_sets_is_found(tmp_path: Path) -> None:
    """`w.x` is undefined: no agent was near a frame, and nothing said why."""
    line = "  if (w.x > 3 || w.waves > 2 || w.waits) w.waits = 1;\n"
    edited(tmp_path, IDLE, IDLE + line)
    said = playtest.unset(tmp_path, SRC)
    assert "an agent.x, an agent.waves." in said and "waits" not in said
    assert playtest.unset(SRC, SRC) == ""


@needs_node
def test_it_says_which_new_condition_never_held(tmp_path: Path) -> None:
    """Two functions that didn't agree on a word: twelve drafts in a row, each told only that no
    picture had changed."""
    waits = """  if (w.task === "swap") {
    // swap it
    w.task = null;
  } else if (now < 0) {
    w.task = "swap_art";
  }
  if (now > 0)
    w.waited = true;
"""
    edited(tmp_path, IDLE, IDLE + waits)
    text = (tmp_path / page.STATIC / "world.js").read_text(encoding="utf-8")
    helper = "function swapIt(w) {\n  w.task = null;\n}\n"
    (tmp_path / page.STATIC / "world.js").write_text(text + "\n" + helper, encoding="utf-8")
    assert playtest.never(tmp_path, SRC).split("\n") == [
        '- never true: if (w.task === "swap")',
        "- never true: } else if (now < 0)",
        "- never called: function swapIt(w)",
    ]
    assert playtest.never(SRC, SRC) == ""


@needs_node
def test_it_says_how_often_a_chance_was_taken(tmp_path: Path) -> None:
    """A good draft was refused, and nobody told it that only its chance was too small."""
    edited(tmp_path, IDLE, IDLE + "  if (Math.random() < 0.00001) {\n    w.waved = 1;\n  }\n")
    said = re.search(r"came by (\d+) times .*0\.00001", playtest.never(tmp_path, SRC))
    assert said and int(said[1]) > 20


@needs_node
def test_a_pose_that_nothing_draws_is_found(tmp_path: Path) -> None:
    edited(tmp_path, IDLE, IDLE + WALKS.replace("return;", 'w.pose = "reach"; return;'))
    said = playtest.unset(tmp_path, SRC)
    assert "nothing draws the pose reach" in said and "tinker" in said


LAST = "  if (w.then) { const then = w.then; w.then = null; then(); return; }\n"
LAMPS = """  if (Math.random() < 0.1) {
    const lamp = things.find(t => t.prop === "lamp");
    sendTo(w, now, [lamp.x, lamp.y], "look", 1, () => { lamp.off = !lamp.off; });
    return;
  }
"""
CROWD = """  for (const o of Object.values(walkers)) {
    if (o.a.activity !== "idle" || moving(o)) continue;
    const f = pick(things.filter(t => t.prop === "frame"));
    if (Math.random() < 0.05) sendTo(o, now, [f.x, f.y], "look", 1);
  }
"""


@needs_node
def test_doing_something_where_they_already_went_by_chance_counts(tmp_path: Path) -> None:
    """Three good drafts were refused: an idle agent had stopped beside that lamp before."""
    edited(tmp_path, LAST, LAST + LAMPS)
    trial = playtest.Trial([playtest.STOPS])
    trial.run(tmp_path, SRC)
    assert not trial.wrong and trial.proven
    assert "changed with an agent standing there: a lamp" in trial.seen


@needs_node
def test_a_swap_that_is_undone_at_once_is_no_swap(tmp_path: Path) -> None:
    """Two drafts passed that rebuilt the floor after each swap, which puts the first pictures
    back. What was seen was one reset of all frames."""
    swap = LAMPS.replace('"lamp"', '"frame"').replace(
        "lamp.off = !lamp.off", "lamp.n = 3; rebuild()"
    )
    edited(tmp_path, LAST, LAST + swap)
    trial = playtest.Trial([playtest.PICTURES])
    trial.run(tmp_path, SRC)
    assert playtest.PICTURES in trial.wrong and not trial.proven
    assert "undone at once" in "; ".join(page.misused("", swap))


@needs_node
def test_always_the_same_frame_is_not_enough(tmp_path: Path) -> None:
    swap = LAMPS.replace('"lamp"', '"frame"').replace(
        "= !lamp.off", "= 0; lamp.n = (lamp.n + 1) % 6"
    )
    edited(tmp_path, LAST, LAST + swap)
    trial = playtest.Trial([playtest.PICTURES])
    trial.run(tmp_path, SRC)
    assert "always the same frame" in trial.wrong


def test_a_name_that_was_looked_up_is_no_damage() -> None:
    """The reviewer sent back good drafts, again and again, for names of the page."""
    trial = playtest.Trial(seen="something")
    said = [
        {"what": x, "happens": "for sure"}
        for x in (
            "The variable 'things' is not defined in the scope of the `think` function.",
            "The code will crash with a ReferenceError.",
            "The `pick` function is used but not defined in the provided snippet.",
            "The agent never goes home.",
        )
    ]
    assert trial.damage(said) == ["The agent never goes home."]
    trial.seen = ""  # nothing ran, so nothing is known
    assert len(trial.damage(said)) == 4


USED = """  if (Math.random() < 0.1) {
    const t = pick(things.filter(t => ["stove", "flowers"].includes(t.prop)));
    sendTo(w, now, [t.x, t.y], "tinker", 1, () => {
      if (t.prop === "stove") burstAt(t, "glow", "embers", 30, -60);
      else DO;
    });
    return;
  }
"""


@needs_node
@pytest.mark.parametrize(
    ("does", "wrong"),
    [
        ("happens(t)", ""),
        ('say(w, "nice")', "ten minutes at: {second}"),
        ('burstAt(t, "#ff0000")', "the same is seen at each"),
    ],
)
def test_something_happens_at_each_thing_they_asked_for(
    tmp_path: Path, does: str, wrong: str
) -> None:
    """Three tries at "use the flowers, the stove or the globe" passed, and each left one out."""
    # two that agents don't use yet: they did use the stove and the flowers once this was merged
    done = playtest.play(SRC).did
    first, second = [x for x in ("pipes", "tree", "fern", "plant") if x not in done][:2]
    used = USED.replace("DO", does).replace("stove", first).replace("flowers", second)
    if "ff0000" in does:
        used = used.replace('burstAt(t, "glow", "embers", 30, -60)', does)
    edited(tmp_path, LAST, LAST + used)
    offered = playtest.shows(SRC)
    trial = playtest.Trial([x for x in offered if x.endswith((f": {first}", f": {second}"))])
    trial.run(tmp_path, SRC)
    assert len(trial.expects) == 2 and trial.proven == (not wrong)
    assert wrong.format(second=second) in trial.wrong


@needs_node
def test_a_rebuilt_floor_has_no_new_pictures(tmp_path: Path) -> None:
    """Watering flowers builds the floor anew. That counted as five pictures changed by agents, so
    from then on any draft at all had half of its proof."""
    line = "function step(dt, now) {\n  if (now % 60 < dt) rebuild();"
    now = changed(tmp_path, "function step(dt, now) {", line)
    assert not now.errors and now.pictures == [] and now.places == 0
    assert "frame.n" not in now.fields


@needs_node
def test_what_was_seen_there_before_is_not_what_a_change_does() -> None:
    def ran(how: dict[str, list[str]]) -> playtest.Played:
        return playtest.Played([], [], {}, {}, {}, how=how)

    both = [x for x in playtest.shows(SRC) if x.endswith((": stove", ": flowers"))]
    was = ran({"flowers": ["#ff9fd0"]})
    now = ran({"flowers": ["#ff9fd0", "#ff0000"], "stove": ["#ff0000"]})
    assert "the same is seen at each" in playtest._alike(both, now, was, SRC)


@needs_node
def test_who_uses_a_thing_stands_beside_it(tmp_path: Path) -> None:
    """In the first good pull request for this, agents stoked the stove from inside the fire."""
    where = 'throw new Error(walk[cellOf(w)[1]][cellOf(w)[0]] ? "inside" : "beside")'
    used = USED.replace("DO", where).replace('burstAt(t, "glow", "embers", 30, -60)', where)
    edited(tmp_path, LAST, LAST + used)
    errors = playtest.play(tmp_path, 2).errors
    assert errors and all("beside" in e for e in errors)


@needs_node
def test_what_goes_on_in_every_frame_is_refused(tmp_path: Path) -> None:
    first = "function interaction(w) {\n"  # asked in every frame, for how to draw the agent
    edited(tmp_path, first, first + "  if (w.uses) happens(w.uses);\n")
    file = tmp_path / page.STATIC / "world.js"
    uses = USED.replace("sendTo(", "w.uses = t; sendTo(").replace("else DO;", "w.uses = null;")
    text = file.read_text(encoding="utf-8").replace(LAST, LAST + uses, 1)
    file.write_text(text, encoding="utf-8")
    trial = playtest.Trial([playtest.STOPS])
    trial.run(tmp_path, SRC)
    assert "it goes on in every frame" in trial.wrong


@needs_node
def test_old_code_may_ask_a_thing_what_it_is(tmp_path: Path) -> None:
    """use(x) asks whether x is a cat. Two good drafts only called it."""
    edited(tmp_path, LAST, LAST + USED.replace("DO", "useOf(t)"))
    assert playtest.unset(tmp_path, SRC) == ""


@needs_node
def test_agents_who_do_nothing_else_any_more_are_no_proof(tmp_path: Path) -> None:
    """A draft passed that sent someone to a frame every 0.3 seconds: 1102 of 1186 stops."""
    edited(tmp_path, "function step(dt, now) {", "function step(dt, now) {\n" + CROWD)
    trial = playtest.Trial([playtest.STOPS])
    trial.run(tmp_path, SRC)
    assert "hardly do anything else" in trial.wrong and not trial.proven


@needs_node
def test_who_is_at_work_is_left_there(tmp_path: Path) -> None:
    line = "function step(dt, now) {\n  if (now > 60) for (const w of Object.values(walkers)) "
    line += 'if (!moving(w)) sendTo(w, now, [things[0].x, things[0].y], "look", 5);'
    now = changed(tmp_path, "function step(dt, now) {", line)
    assert "at work was sent away" in "; ".join(now.errors)


def test_only_a_request_about_pictures_has_to_show_other_pictures() -> None:
    both = [*playtest.SHOWS, playtest.STOPS]
    assert playtest.promised(both, "Switch a lamp off") == [playtest.STOPS]
    assert playtest.promised(both, "Swap the art in the frames") == list(playtest.SHOWS)


def test_a_trial_says_what_was_missed_and_what_is_proven(monkeypatch: pytest.MonkeyPatch) -> None:
    was = playtest.Played([], [], {"desk": 9}, {}, {}, steps=100)
    walked = playtest.Played([], [], {"desk": 9, "frame": 9}, {}, {}, steps=100)
    swapped = playtest.Played([], [1] * 5, {"desk": 9, "frame": 9}, {}, {}, steps=100)
    lazy = playtest.Played([], [1] * 5, {"desk": 9, "frame": 9}, {}, {}, steps=10)
    monkeypatch.setattr(playtest, "can", lambda src: True)
    monkeypatch.setattr(playtest, "unset", lambda src, base: "")
    monkeypatch.setattr(playtest, "never", lambda src, base: "- never true: if (x)")
    new, base = Path("new"), Path("base")
    trial = playtest.Trial([playtest.PICTURES, playtest.STOPS])
    for now, wrong, proven in ((walked, True, False), (swapped, False, True), (lazy, False, False)):
        floors = {new: now, base: was}
        monkeypatch.setattr(playtest, "play", lambda src, floors=floors: floors[src])
        assert "beside a frame: 9 times" in trial.run(new, base)
        assert (bool(trial.wrong), trial.proven) == (wrong, proven)
        assert ("never true: if (x)" in trial.wrong) == wrong
    trial.remarks = ["A redundant check."]
    assert "A redundant check." in trial.told() and "The first time" not in trial.told()


@needs_node
def test_the_lock_holds(tmp_path: Path) -> None:
    script = tmp_path / "try.js"
    script.write_text(
        """const said = {}, t = async (n, f) => { try { await f(); said[n] = "did it"; }
          catch (e) { said[n] = String(e.code || (e.cause && e.cause.code) || e.message); } };
        (async () => {
          await t("read", () => require("fs").readFileSync(__dirname + "/other"));
          await t("write", () => require("fs").writeFileSync(__dirname + "/new", "x"));
          await t("run", () => require("child_process").execSync("whoami"));
          await t("net", () => new Promise((ok, no) =>
            require("net").connect(9, "127.0.0.1").on("connect", ok).on("error", no)));
          await t("text", () => new Function("return 1")());
          console.log(JSON.stringify(said));
        })();""",
        encoding="utf-8",
    )
    (tmp_path / "other").write_text("secret", encoding="utf-8")
    done = subprocess.run(
        [shutil.which("node") or "node", *locked(script)], capture_output=True, check=False
    )
    said = json.loads(done.stdout)
    assert [said[x] for x in ("read", "write", "run", "net")] == ["ERR_ACCESS_DENIED"] * 4
    assert "Code generation" in said["text"]


def test_only_this_script_runs_and_only_for_who_may_code() -> None:
    argv = ["node", *locked(playtest.RUNNER)]
    check_command(Role.EFFICIENCY, argv)
    for role, bad in ((Role.EXECUTOR, argv), (Role.EFFICIENCY, ["node", str(playtest.RUNNER)])):
        with pytest.raises(PolicyViolation):
            check_command(role, bad)


def test_names_that_nothing_declares() -> None:
    static = SRC / page.STATIC / "world.js"
    assert "agents" in page.unknown(static, "function f(w) { agents.push(w); }")
    assert page.unknown(static, "function pet(w) { const a = things; walkers[w] = a; }") == []
    assert "think" in page.callers(static, "goTo")
