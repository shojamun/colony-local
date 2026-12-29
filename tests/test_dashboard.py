from __future__ import annotations

import json
import runpy
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from colony.api import create_app
from colony.budget import ClaudeBudget
from colony.dashboard import scene as dash
from colony.dashboard.wardrobe import LOOKS
from colony.logs import EventLog
from colony.models import SMART_MODEL
from colony.people import NAMES
from colony.store import Store

ROOT = Path(__file__).resolve().parents[1]
JOBS = [
    *runpy.run_path(str(ROOT / "projects" / "dashboard" / "jobs.py"))["JOBS"],
    *runpy.run_path(str(ROOT / "projects" / "dashboard" / "game_jobs.py"))["JOBS"],
]
ADOPTED = Path(dash.__file__).parent


@pytest.mark.parametrize("job", JOBS, ids=[j["module"] for j in JOBS])
def test_adopted_module_still_passes_its_acceptance_tests(job, tmp_path):
    """What we merged must pass the same tests the agent's version passed, in the same sandbox."""
    from colony.agents import JobSpec, run_tester

    shutil.copy(ADOPTED / f"{job['module']}.py", tmp_path)
    run = run_tester(JobSpec(job["name"], job["module"], job["spec"], job["tests"]), tmp_path)
    assert run.ok, run.output


def ev(event, ts, agent=None, **kw):
    return {"event": event, "ts": ts, "agent": agent, **kw}


def test_floor_is_connected():
    for name, start in dash.STATIONS.items():
        for other in dash.STATIONS.values():
            assert dash.route(dash.GRID, start, other), f"no way from {name} to {other}"


def test_scene_shows_one_team_and_the_staff_when_idle():
    s = dash.scene([], now=100.0)
    names = [a["name"] for a in s["agents"]]
    assert names == ["executor-1", "tester-1", "lead-1", *dash.STAFF]
    for a in s["agents"]:
        assert a["activity"] == "idle" and a["bubble"] == []
        assert a["route"] == [list(dash.STATIONS[f"desk_{a['name']}"])]
    assert s["paused"] is False and s["jobs"] == [] and s["feed"] == [] and s["workers"] == []


def test_each_worker_gets_its_own_team_and_bench():
    events = [
        ev("job.started", 95.0, worker="wA", job="fizzbuzz"),
        ev("model.call", 96.0, "executor", worker="wA"),
        ev("test.run", 97.0, "tester", worker="wB", passed=3, failed=1),
        ev("model.call", 98.0, "executor", worker="wC"),
        ev("model.call", 99.0, "executor", worker="wD"),
    ]
    s = dash.scene(events, now=100.0)
    by = {a["name"]: a for a in s["agents"]}
    assert [a["name"] for a in s["agents"] if a["team"]] == [
        f"{r}-{k}" for k in (1, 2, 3, 4) for r in ("executor", "tester", "lead")
    ]
    assert by["executor-1"]["station"] == "workbench_1"
    assert by["executor-1"]["bubble"] == ["writing fizzbuzz"]
    assert by["tester-2"]["station"] == "test_bench_2"
    assert by["tester-2"]["bubble"] == ["3 passed, 1 failed"]
    assert by["executor-3"]["route"][-1] == list(dash.STATIONS["workbench_3"])
    assert by["executor-4"]["station"] == "workbench_1"  # a 4th worker shares bench 1
    assert by["executor-4"]["route"][0] == list(dash.STATIONS["desk_executor-1"])
    assert [w["team"] for w in s["workers"]] == [1, 2, 3, 4]
    # the page looks every agent's station up in this table: none may be missing
    assert all(a["station"] in s["stations"] for a in s["agents"])
    idle = dash.scene([ev("worker.started", 90.0, worker=w) for w in "abcde"], now=100.0)
    assert idle["stations"]["desk_lead-5"] == list(dash.STATIONS["desk_lead-2"])


def test_agents_walk_to_their_station():
    events = [
        ev("model.call", 99.0, "executor", worker="w"),
        ev("test.run", 99.0, "tester", worker="w"),
    ]
    s = dash.scene(events, 100.0)
    by = {a["name"]: a for a in s["agents"]}
    ex = by["executor-1"]
    assert ex["station"] == "workbench_1"
    assert ex["route"][0] == list(dash.STATIONS["desk_executor-1"])
    assert ex["route"][-1] == list(dash.STATIONS["workbench_1"])
    assert by["tester-1"]["route"][-1] == list(dash.STATIONS["test_bench_1"])


def test_xp_achievements_stats_and_timeline():
    events = [
        ev("job.started", 10.0, worker="wA", job="x"),
        ev("model.call", 11.0, "executor", worker="wA", model=SMART_MODEL, tokens_out=40),
        ev("test.run", 12.0, "tester", worker="wA", passed=2, failed=0),
        ev("lint.run", 12.5, "tester", worker="wA", issues=0),
        ev("worker.finished", 13.0, worker="wA", stage="done", attempts=1),
    ]
    s = dash.scene(events, now=20.0)
    assert s["workers"] == [{"team": 1, "worker": "wA", "xp": 130, "level": 1, "progress": 0.15}]
    assert s["achievements"] == ["big-brain", "clean-code", "first-job"]
    assert s["stats"]["worker 1"]["tokens"] == 40 and s["stats"]["worker 1"]["done"] == 1
    assert s["timeline"]["counts"][-1] == 5 and len(s["timeline"]["spark"]) == 30


def test_everyone_rests_while_paused():
    s = dash.scene([ev("gpu.yield", 99.0, "efficiency", top="game.exe")], 100.0)
    assert s["paused"] is True
    assert {a["station"] for a in s["agents"]} == {"breakroom"}
    assert all(a["bubble"] == [] for a in s["agents"])
    assert s["feed"] == ["just now \u00b7 pausing: game.exe is using the GPU"]


def test_jobs_counts_and_feed_order():
    events = [
        ev("job.submitted", 1.0, task_id="a", job="fizzbuzz"),
        ev("job.submitted", 2.0, task_id="b", job="rle"),
        ev("worker.claimed", 3.0, "manager", task_id="a"),
        ev("worker.finished", 4.0, task_id="a", stage="done"),
    ]
    s = dash.scene(events, now=4.0)
    assert s["counts"] == {"done": 1, "queued": 1}
    assert s["feed"][0].endswith("fizzbuzz done")
    assert s["feed"][-1].endswith("fizzbuzz queued")


def test_bad_events_do_not_break_the_feed():
    events = [ev("test.run", 1.0, "tester"), {"ts": None, "event": "log.malformed"}]
    s = dash.scene(events, now=1.0)
    assert s["feed"] == []


def test_feed_is_capped():
    events = [ev("model.call", float(i), "executor") for i in range(50)]
    assert len(dash.scene(events, now=50.0)["feed"]) == dash.FEED_LINES


def test_tail_reads_only_whole_recent_lines(tmp_path):
    log = EventLog(tmp_path / "e.jsonl")
    for i in range(200):
        log.emit("model.call", agent="executor", n=i)
    events = dash.tail_events(log.path, max_bytes=1000)
    assert 0 < len(events) < 200
    assert all(e["event"] == "model.call" for e in events)
    assert events[-1]["n"] == 199
    assert dash.tail_events(tmp_path / "missing.jsonl") == []


def test_assets_animate_everyone_in_the_clothes_they_chose():
    a = dash.assets()
    assert set(a["sprites"]) == {n for some in NAMES.values() for n in some} | {"you"}
    for one in a["sprites"].values():
        walk, idle = one["walk"], one["idle"]
        assert len(walk) == 4 and len(idle) == 2 and walk[1] != walk[0]  # a foot lifts
        assert {len(r) for f in walk + idle for r in f} == {12}  # outlined: 2 wider
        assert {k for f in walk + idle for r in f for k in r} <= {".", *one["palette"]}
    looks = [(x["walk"][0], tuple(x["palette"].values())) for x in a["sprites"].values()]
    assert all(looks.count(x) == 1 for x in looks)  # nobody is anybody else's double
    assert a["curves"]["hop"][16] == 1.0 and a["curves"]["smooth"][-1] == 1.0
    done = a["effects"]["done"]
    assert len(done) == int(dash.EFFECT_S * dash.FPS) and len(done[0]) == 24
    assert done[0][0][2] == 1.0 and done[-1][0][2] < 0.1  # fades out


def test_stream_sends_a_scene_then_new_events(tmp_path):
    import asyncio

    log = EventLog(tmp_path / "e.jsonl")
    log.emit("job.submitted", task_id="a", job="fizzbuzz")
    ticks = iter(range(10**6))

    async def run():
        out = []
        polls = 0

        async def disconnected():
            nonlocal polls
            polls += 1
            if polls == 2:  # between the first and second poll, a new event arrives
                log.emit("worker.claimed", agent="manager", task_id="a", worker="wA")
            return polls > 3

        async for msg in dash.stream(
            log.path, lambda: float(next(ticks)), disconnected, poll_s=0, refresh_s=1000
        ):
            out.append(json.loads(msg.removeprefix("data: ")))
        return out

    msgs = asyncio.run(run())
    assert len(msgs) == 2  # one at connect, one for the new event, none while nothing changed
    assert msgs[0]["new"] == [] and msgs[0]["scene"]["jobs"][0]["stage"] == "queued"
    assert [e["event"] for e in msgs[1]["new"]] == ["worker.claimed"]
    assert msgs[1]["scene"]["jobs"][0]["stage"] == "working"


def test_api_serves_page_scene_and_assets(tmp_path):
    store = Store(tmp_path / "c.db")
    log = EventLog(tmp_path / "logs" / "e.jsonl")
    log.emit("job.submitted", task_id="a", job="fizzbuzz")
    app = create_app(store, ClaudeBudget(store), log)
    with TestClient(app) as c:
        assert c.get("/", follow_redirects=False).headers["location"] == "/dashboard"
        page = c.get("/dashboard")
        assert page.status_code == 200 and "<canvas" in page.text
        assert page.headers["cache-control"] == "no-cache"  # a new version shows on reload
        s = c.get("/dashboard/scene").json()
        assert s["jobs"] == [{"id": "a", "name": "fizzbuzz", "stage": "queued"}]
        assets = c.get("/dashboard/assets").json()
        assert set(assets["sprites"]) == set(LOOKS)
        json.dumps(s)  # plain JSON all the way down


def test_streak_is_only_unlocked_once():
    # Found in review: the agent's version listed "streak-5" again for a second streak.
    from colony.dashboard.achievements import unlocked

    done = {"event": "worker.finished", "stage": "done", "attempts": 1}
    fail = {"event": "worker.finished", "stage": "failed"}
    assert unlocked([done] * 5 + [fail] + [done] * 5).count("streak-5") == 1


def test_only_running_workers_are_on_the_floor():
    events = [
        ev("worker.started", 0.0, worker="old"),
        ev("model.call", 1.0, "executor", worker="old"),
        ev("worker.stopped", 2.0, worker="old"),
        ev("model.call", 3.0, "executor", worker="crashed"),
        ev("worker.started", 900.0, worker="new"),
        ev("model.call", 995.0, "executor", worker="new"),
    ]
    s = dash.scene(events, now=1000.0)
    assert [w["worker"] for w in s["workers"]] == ["new"]
    by = {a["name"]: a for a in s["agents"]}
    assert by["executor-1"]["activity"] == "thinking"  # team 1 is reused by the new worker
    assert "executor-2" not in by
    # a worker that sends events again after stopping is back
    events.append(ev("worker.started", 999.0, worker="old"))
    assert [w["worker"] for w in dash.scene(events, now=1000.0)["workers"]] == ["new", "old"]


def test_page_script_parses(tmp_path):
    # A syntax error in the page only shows up in a browser; Node catches it here.
    import re
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    html = (ADOPTED / "static" / "index.html").read_text("utf-8")
    script = re.search(r"<script>(.*)</script>", html, re.S)
    assert script
    js = tmp_path / "page.js"
    js.write_text(script.group(1), encoding="utf-8")
    run = subprocess.run([node, "--check", str(js)], capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr


def test_api_serves_art_and_reports_and_notices_new_art(tmp_path):
    from colony import reporter
    from colony.floor import art

    store = Store(tmp_path / "c.db")
    log = EventLog(tmp_path / "logs" / "e.jsonl")
    app = create_app(store, ClaudeBudget(store), log)  # art and reports default under tmp_path
    with TestClient(app) as c:
        a = c.get("/dashboard/assets").json()
        assert a["art_sources"]["palette"] == "default"
        assert a["art"] == art.default_art().model_dump(mode="json")
        assert len(a["fixtures"]) == len(dash.STATIONS)
        before = a["art_version"]
        pal = art.default_palette().model_dump()
        pal["colors"]["accent"] = "#ff4fa0"
        (tmp_path / "art").mkdir()
        (tmp_path / "art" / "palette.json").write_text(json.dumps(pal), encoding="utf-8")
        a = c.get("/dashboard/assets").json()
        assert a["art_version"] != before
        assert a["art_sources"]["palette"] == "management"
        assert a["art"]["palette"]["colors"]["accent"] == "#ff4fa0"

        assert c.get("/reports").json() == []
        r = reporter.build(store, log, 0.0, title="t")
        reporter.save(r, tmp_path / "reports")
        assert [x["title"] for x in c.get("/reports").json()] == ["t"]
        assert c.get(f"/reports/{r['id']}").json()["title"] == "t"
        assert c.get("/reports/..%2Fc").status_code == 404


def test_squad_leads_and_new_staff_have_desks_and_speak() -> None:
    events = [
        ev("worker.started", 1.0, worker="wA"),
        ev("squad.update", 95.0, "lead-1", worker=None, status="struggling", text="x"),
        ev("quality.review", 96.0, "quality", score=6),
        ev("resolver.resolved", 97.0, "log_reviewer", signature="forbidden_import:numpy"),
    ]
    s = dash.scene(events, now=100.0)
    by = {a["name"]: a for a in s["agents"]}
    assert by["lead-1"]["bubble"] == ["struggling"]
    assert by["quality"]["bubble"] == ["quality 6/10"]
    assert by["log_reviewer"]["bubble"] == ["fixed: forbidden", "import"]
    for name in ("lead-1", "quality", "reporter"):
        assert by[name]["route"][0] in [list(p) for p in dash.STATIONS.values()]


def test_api_shows_what_the_team_knows(tmp_path):
    from colony.lessons import add_lesson

    store = Store(tmp_path / "c.db")
    log = EventLog(tmp_path / "logs" / "e.jsonl")
    add_lesson(store, "executor", "token_limit", "Keep it compact.")
    log.emit("squad.update", agent="lead-1", team=1, status="stuck", job="j", text="Squad 1: stuck")
    log.emit("quality.review", agent="quality", job="job: j", score=4, issues=["x"])
    log.emit(
        "resolver.resolved",
        agent="log_reviewer",
        signature="token_limit",
        seen=3,
        audience="executor",
        lesson="Keep it compact.",
    )
    with TestClient(create_app(store, ClaudeBudget(store), log)) as c:
        s = c.get("/staff").json()
    assert s["squads"][0]["status"] == "stuck"
    assert s["lessons"]["executor"] == ["Keep it compact."]
    assert s["quality"][0]["score"] == 4 and s["resolver"][0]["kind"] == "resolved"
    assert s["efficiency"] is None and s["standup"] == []
