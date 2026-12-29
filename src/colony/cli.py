"""The command line: what `colony` can be told."""

from __future__ import annotations

import argparse
from pathlib import Path

from colony.models import SMART_MODEL, WORKER_MODEL

DASHBOARD = "http://127.0.0.1:8765"
DEFAULT_GOAL = (
    "A production-quality pixel-art game. Dark, atmospheric rooms carved out of the "
    "darkness by warm lamplight and cool glowing machines; rich, cool colours; detailed, "
    "readable floors and props; each room with its own character and life (drifting "
    "embers, dust, spores, dripping water); agents who visibly use the furniture while they "
    "work and wander, sit and chat when idle. Every frame should look intentional and nice."
)


def _running(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    sub.add_parser("down", help="stop everything `colony up` started")
    up = sub.add_parser("up", help="start everything and keep it running")
    up.add_argument("--remote", action="store_true", help="also reachable from your phone")
    pz = sub.add_parser("pause", help="pause every agent at its next safe point")
    pz.add_argument("--reason", default="")
    pz.add_argument("--for", dest="for_", default="", help="resume on its own after: 30m, 2h, 1d")
    sub.add_parser("resume", help="carry on after a pause")


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="colony")
    sub = ap.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="run the control plane")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument(
        "--remote",
        action="store_true",
        help="reachable from your phone and other computers (needs the printed link)",
    )
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--tick", type=float, default=15.0, help="maintenance interval, seconds")
    worker = sub.add_parser("worker", help="run jobs from the queue")
    worker.add_argument("--model", default=WORKER_MODEL)
    worker.add_argument("--once", action="store_true", help="run one job (if any), then exit")
    worker.add_argument("--drain", action="store_true", help="run until the queue is empty")
    submit = sub.add_parser("submit", help="put jobs on the queue")
    submit.add_argument("file", nargs="?", type=Path)
    submit.add_argument("--toy", action="store_true", help="submit the six toy jobs")
    ak = sub.add_parser("ask", help="ask for anything; the front desk finds the right teams")
    ak.add_argument("request")
    ak.add_argument("--after", metavar="ID", help="the request this follows up on, or: last")
    sub.add_parser("desk", help="answer requests as they come in")
    sub.add_parser("inbox", help="questions waiting for you")
    dr = sub.add_parser("direct", help="management directs the dashboard's art")
    dr.add_argument("--goal", default=DEFAULT_GOAL, help="the brief, or @file to read it")
    dr.add_argument("--slots", default="palette,tiles,props,decor,idle")
    dr.add_argument("--rounds", type=int, default=2)
    dr.add_argument("--model", default=SMART_MODEL)
    dr.add_argument("--resume", action="store_true", help="carry on the stopped plan")
    dr.add_argument("--fresh", action="store_true", help="discard a stopped plan, start anew")
    ar = sub.add_parser("art", help="order a piece of pixel art, for any project")
    ar.add_argument("what", help="what to make, in a sentence or two")
    ar.add_argument("--name", help="what people must recognise it as; by default, the order")
    ar.add_argument("--kind", choices=["object", "tile"], default="object")
    ar.add_argument("--size", default="28x28", help="the most room there is, e.g. 32x32")
    ar.add_argument("--look", default="Clean, readable pixel art.", help="the project's style")
    ar.add_argument("--palette", default="", help="its colours, e.g. wood=#6b4a2f,glow=#58d8ff")
    ar.add_argument("--tool", choices=["find", "draw", "both"], help="or let the director pick")
    ar.add_argument("--out", type=Path, help="the folder to write to; by default, var/orders")
    ar.add_argument("--model", default=SMART_MODEL)
    rd = sub.add_parser("read", help="read web pages, and get facts or a table out of them")
    rd.add_argument("urls", nargs="+", metavar="URL", help="https only; opens just these sites")
    what = rd.add_mutually_exclusive_group()
    what.add_argument("--ask", metavar="QUESTION", help="facts that answer it, with quotes")
    what.add_argument("--fields", metavar="A,B", help="a table of the items listed on the page")
    rd.add_argument("--follow", type=int, default=0, metavar="N", help="read N linked pages too")
    rd.add_argument("--browser", action="store_true", help="open them in a browser right away")
    rd.add_argument("--fresh", action="store_true", help="don't use a copy from the last day")
    rs = sub.add_parser("research", help="have a researcher answer a question from the web")
    rs.add_argument("question")
    rs.add_argument("--json", action="store_true", help="everything it found, for programs")
    st = sub.add_parser("sites", help="the sites researchers may open")
    st.add_argument("--allow", action="append", default=[], metavar="SITE")
    st.add_argument("--remove", action="append", default=[], metavar="SITE")
    im = sub.add_parser("improve", help="review and improve Colony whenever it is idle")
    im.add_argument("--goal", default=DEFAULT_GOAL, help="the brief, or @file to read it")
    im.add_argument("--slots", default="palette,tiles,props,decor,idle", help="slots to improve")
    im.add_argument("--per-run", type=int, default=3, help="slots planned per run")
    im.add_argument("--rounds", type=int, default=1, help="rounds per run")
    im.add_argument("--every", type=float, default=60.0, help="seconds between idle checks")
    im.add_argument("--cooldown", type=float, default=300.0, help="rest between runs, seconds")
    im.add_argument("--model", default=SMART_MODEL)
    im.add_argument("--once", action="store_true", help="check once (run if idle), then exit")
    im.add_argument("--dashboard", default=DASHBOARD, help="the dashboard the UI team checks")
    im.add_argument(
        "--no-optimize", action="store_true", help="don't experiment with settings when idle"
    )
    _running(sub)
    rep = sub.add_parser("report", help="write a detailed report of recent work")
    rep.add_argument("--minutes", type=float, default=60.0, help="how far back to look")
    rep.add_argument("--since", type=float, help="start time (unix seconds); overrides --minutes")
    rep.add_argument("--title", default="Run report")
    rep.add_argument("--no-story", action="store_true", help="facts only, no model narrative")
    rep.add_argument("--model", default=SMART_MODEL, help="model that writes the narrative")
    dv = sub.add_parser("deep-review", help="print the evidence, or hand in the findings")
    dv.add_argument("--submit", metavar="FILE", help="check these findings (JSON) and post them")
    ev = sub.add_parser("eval", help="try the teams on cases with known answers")
    ev.add_argument("groups", nargs="*", help="route plan accept check writing research art code")
    ev.add_argument("--quick", action="store_true", help="only the groups that take seconds a case")
    ev.add_argument("--only", default="", help="cases with this in their name, e.g. code/tax")
    ev.add_argument("--tries", type=int, help="how often to try each case")
    ev.add_argument("--save", action="store_true", help="make this run the baseline")
    sub.add_parser("health", help="print a health report")
    sub.add_parser("review", help="run the log reviewer once")
    return ap
