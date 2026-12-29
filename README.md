# Colony

An always-on, hierarchical multi-agent system. Local models do the bulk of the work,
and Claude is called sparingly, within a Claude Pro budget.

> **Experimental.** Built and tested on one Windows 11 PC with a 12 GB graphics card. It runs code
> written by local models, and can change its own code through pull requests. Read
> [SECURITY.md](SECURITY.md) first, and use a fork of your own if you want it to improve itself.

## Tiers

| Tier | Roles | Can change system code? |
|---|---|---|
| System | `log_reviewer` (the resolver), `efficiency` | Yes, on branches via PR only |
| Management | `manager`, `best_practice`, `quality`, `squad_lead`, `art_director`, `reporter` | No (the reporter writes only reports) |
| Workers | `researcher`, `executor`, `tester` | No (project workspace only) |

Ground rules live in [`src/colony/policy.py`](src/colony/policy.py) and are covered by tests.

## Phase 1 contents

- `schemas.py`: typed messages (`TaskSpec`, `Result`, `VerificationReport`, `Question`, `Decision`)
- `store.py`: SQLite task queue with atomic claims and leases, message bus, key-value state
- `budget.py`: Claude call governor (daily share + reserve for critical work + rate-limit cooldown)
- `logs.py`: append-only JSON-lines event log
- `models.py`: Ollama client, plus record/replay clients so tests run without models
- `reviewer.py`: rule-based log reviewer (error spikes, policy violations, stuck/dead tasks, slow calls)
- `api.py`: control plane HTTP API on localhost, with a background maintenance loop
- `scripts/benchmark.py`: picks local model sizes for the GPU

## Setup (Windows)

Smart App Control blocks unsigned Python builds, so use the signed python.org build:

```powershell
winget install Python.Python.3.12 Git.Git GitHub.cli Ollama.Ollama
uv sync --python "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
uv run pytest -q
```

Run it:

```powershell
uv run colony serve            # http://127.0.0.1:8765/health
uv run colony health
uv run colony submit --toy     # queue jobs, then run a worker on them
uv run colony worker --drain
uv run colony report           # a detailed report of the last hour, also in the dashboard's journal
uv run colony direct           # management sets the art direction, workers draw, leads review
uv run colony up --remote      # start everything (models, dashboard, improve) and keep it running
uv run colony improve          # leave running: reviews and improves Colony whenever it is idle
```

See [docs/WORKERS.md](docs/WORKERS.md) for jobs, workers and the inbox, and
[docs/TEAMS.md](docs/TEAMS.md) for asking the teams for anything, [docs/EVALS.md](docs/EVALS.md)
for testing how good they are,
[docs/MANAGEMENT.md](docs/MANAGEMENT.md) for the management team, the always-on agents, the reporter and how management plans work.

**Pause and resume.** `colony pause` (or the dashboard's Pause button) stops every agent at
its next safe point, before a model call or before taking new work; they wait in place and
keep their jobs. `colony resume` carries on. Progress is saved as it goes: each job at the
start of every round, and a management plan after every step. So a run that was stopped
(killed, crashed, or the PC slept or restarted) picks up where it was: jobs resume from their
last round when claimed again, and `colony direct --resume` continues a stopped plan.

A pause can end on its own: `colony pause --for 2h`, or pick a length next to the dashboard's
Pause button (1 hour by default; "until resumed" keeps the old behaviour). Agents carry on as
soon as the time is up, and the dashboard's feed says the timer resumed it.

**From your phone or another computer.** `colony serve --remote` listens on your network, not
only this PC, and prints a link with an access token. Open it once on each device; a cookie
keeps you in after that. Without the token other devices get nothing (this PC needs none).
The token is in `var/remote_token`; delete it to lock every device out. Windows only lets the
phone in if the Wi-Fi is a Private network and Python is allowed through the firewall there.

From anywhere: install Tailscale on the PC and the phone (same account), then on the PC run
`tailscale serve --bg 8765`. It prints an `https://<pc>.<tailnet>.ts.net` address that only
your own devices can reach; add `/?token=...` the first time. Requests that come through it
still need the token. Never use `tailscale funnel` for this: that puts it on the internet.

**Keeping it running.** `colony up` starts Ollama (if it isn't up), the dashboard and the
improvement loop, and starts any of them again when it stops. Ctrl+C stops them all. A second one
won't start while the first runs.

To have Windows start it whenever you sign in, without a window: `scripts\autostart.ps1`
(`-Remove` takes that away again). `Start-ScheduledTask Colony` starts it now, and `colony down`
stops it from anywhere, with its work saved. Ending the task in Windows only closes the hidden
window; Colony goes on. Its output is in `var/logs/up.out`. Run the script again if the folder moves.

**Who they are.** Every agent chose a name (`people.py`) and what to wear (`dashboard/wardrobe.py`
has the pieces, `looks.json` the choices). They are on the floor and on their card.

**Changes you ask for.** Ask in the chat for a change to Colony itself, such as "make the cat follow
the busiest agent". The front desk searches all the code, reads what it concerns and puts a
plan on the Plans page (`asked.py`); the builder tries it when idle. It can change Python functions and, in `play.js` and
`world.js`, how the floor is drawn (`page.py`). You merge what comes out.

**Audits.** Once a day while idle, the audit team (`audit.py`) checks that Colony itself is sound:
timing (is the log whole, does all that starts also end), efficiency (where the models' time goes,
who got slower), upkeep (unused and duplicate code, files that grow) and security (it tries the ways
in as another website and another device). Code measures everything; nothing is fixed by whoever finds
it. Problems go on the Plans tab, where the builder picks them up, and every audit is under History.

**Bigger plans.** Once a day while idle, the architecture review (`architect.py`) measures how
work flows and the shape of the code, and the UI team (`ui_team.py`) opens the real dashboard at
phone, tablet and desktop size and measures how easy it is to use. The UI team fixes what sizes
and colours can fix. Everything else becomes a proposal in the dashboard's **Plans** tab, with
its evidence. A proposal closes itself when the problem is no longer measured.

**Building its own improvements.** Whenever Colony is idle, the builder (`builder.py`) works
through the Plans tab by itself, most important first. It also measures the code every six hours,
so there is work when no review found any. Local models rewrite one function at a time in
Colony's own copy of the repo (`var/repo`). Code checks each change: it may not touch the ground
rules, the sandbox or the builder, reach further than the code did, or lose a condition when it
should only move code. Then it opens a pull request, and GitHub runs the tests; the new code never
runs on this PC before it is merged. If the tests fail it gets one more try, then it closes the
pull request. You can accept a plan (built next) or decline it (never built). A change that code
found to only move code is merged by Colony itself once the tests pass; you merge anything that
changes behaviour. After a merge, `colony up` waits until nothing is running, moves to the new
code and restarts (`update.py`). If the new code doesn't start or a program stops within three
minutes, it goes back to the old commit and stops merging until somebody has looked. It never
installs packages and never updates over changes you made yourself.
It can't change the dashboard's page or add files yet.

**Better AI.** The coach also plans rewrites of what the agents are told (`prompting.py`). For the
weakest team it runs the missed tests again, reads what the agents wrote, and plans up to three
changes, guided by `playbooks/prompt_engineer.md`, which holds what has and hasn't worked here. The
plans are on the Plans tab, and declining one stops it. Each is written out and tried in memory:
first on the misses, then on every test of the team, old and new text in turn, up to three times. Only one that wins by
more than luck, also on tests it never saw, and lets no more wrong results through, becomes a pull
request. You merge it, because it changes behaviour.

Limits of the builder: one build at a time, five waiting for you, six test runs a day.

**Improving on its own.** `colony improve` checks every minute whether Colony is idle: not
paused, no jobs on the queue, no plan running, and no game on the GPU. When it is, it finishes
any stopped plan, then runs one round on the three slots that went longest without getting
better. A slot that misses three times in a row backs off (6 hours, doubling up to a day), so other
work goes first.
It rests 5 minutes between runs. The PC stays awake for as long as the loop runs (the screen
may turn off), and can sleep again once it stops. Ctrl+C stops it after the current run.

**Always looking for optimizations.** When Colony has been idle for an hour (or six hours
pass without an experiment), the same loop has the efficiency agent run a trial: three
recent real jobs Colony once finished, rebuilt and tested again under one changed setting
(another model, thinking on, a smaller context). The first trial measures what Colony uses
now. A setting that passes as many jobs in at most 85% of the time, or more jobs in about
the same time, is a finding: logged, sent to management and the resolver, and shown under
History → Optimizations with its numbers. It is then measured on up to 12 different jobs, and
confirmed or dropped. Findings are not applied automatically; changing
settings goes through a PR. Every number is measured again after a week. Trials run outside
the queue and still wait for pauses and games. `colony improve --no-optimize` turns it off.

**Getting better at the work.** After ten idle minutes the same loop tests the teams on the
[evals](docs/EVALS.md), one case at a time (the code team six at once, as its two models take turns), and works on the weakest (`coach.py`). Code decides
everything: what to test, who is weakest, and what counts as better. A local model only writes the
idea, a short instruction for that team. It is adopted if it wins by more than luck, also on cases
it was never shown, and lets no more wrong results through. Adopted instructions are used from the
next request on. If a team got worse because its code changed, that becomes a plan on the Plans
tab, for the builder. No Claude session is needed. Scores and ideas are under History.

**Deep review.** Rules only find what somebody thought to measure, so a Claude session can
review everything: `colony deep-review` prints the evidence (what retries achieve, where the
time goes, what the code looks like), Claude reads the code behind it, and
`colony deep-review --submit FILE` puts its findings on the Plans tab. Findings that quote code
that isn't there, or have no number, are refused. It also looks for better models and tools.
See [docs/DEEP-REVIEW.md](docs/DEEP-REVIEW.md).

**Memory.** Management remembers every attempt on each art slot: what was asked for, the outcome,
who decided and why, the score, and the notes from the reviewer, quality and the art director. The
manager sees how each slot went lately in a line, the reviewer sees its past scores, and a new
plan starts from the last plan's notes. The dashboard's **History** tab shows every plan (back
to the first, from the reports) and what management remembers about each slot.

The dashboard is at http://127.0.0.1:8765/dashboard while `colony serve` runs. Its floor is a
small world: click or tap anything to use it, drag and zoom to look around, walk with the arrow
keys and press E next to things. It was
Colony's first project, mostly built by its own agents: see
[docs/reports/dashboard-build.md](docs/reports/dashboard-build.md).

Pick models:

```powershell
ollama pull gemma4:12b  # management, reviews and art jobs
ollama pull qwen3:14b   # jobs on the queue, second opinions
uv run python scripts/benchmark.py qwen3:14b --repeats 3
```

Ollama settings for a 12 GB card (user environment variables, then restart Ollama). With
them qwen3:14b fits on the GPU with Colony's 8192-token context: about 48 tokens/s, against
4-13 when it spilled to the CPU with 3 slots and a full-size cache.

| Variable | Value |
|---|---|
| `OLLAMA_NUM_PARALLEL` | `2` |
| `OLLAMA_FLASH_ATTENTION` | `1` |
| `OLLAMA_KV_CACHE_TYPE` | `q8_0` (half the memory of the default cache) |

## Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `COLONY_HOME` | `./var` | database + logs |
| `COLONY_OLLAMA_URL` | `http://127.0.0.1:11434` | local inference server |
| `COLONY_GPU_IGNORE` | (none) | more app names, comma-separated, that never count as a game |
| `COLONY_CLAUDE_WEEKLY_CALLS` | `100` | weekly Claude call target; tune to your Pro usage |

## CI

- `ci.yml`: ruff, format check, mypy (strict), pytest on Ubuntu + Windows, on every push and PR.
- Real-model checks aren't part of CI, as they need a graphics card. Run them on your own PC:
  `$env:COLONY_LIVE = "1"; uv run pytest -q -m live`
- `main` is guarded locally by [`.githooks/pre-push`](.githooks/pre-push): no direct pushes to
  `main`, no force pushes, no remote branch deletions. Every change goes through a PR that you merge
  after CI passes. Enable it once per clone:

  ```powershell
  git config core.hooksPath .githooks
  ```

  Turn on GitHub branch protection for `main` as well: the hook only guards clones that enabled it. Before system agents open PRs, give
  them their own limited token (push branches only, no admin, no merge).

## Licence

[Apache-2.0](LICENSE). Work by others that Colony builds on is listed in
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
