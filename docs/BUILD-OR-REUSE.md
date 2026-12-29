# Build or reuse

Before building something, look for a tool that already does it better. Reuse it unless ours
is small, fits a need the tool doesn't cover, or measured better. Last audit: 2026-12-23.

## Reused already

FastAPI and uvicorn (server), pydantic (validation), SQLite (storage), Ollama (models),
pytest, ruff and mypy (checking agent code), Tailscale (remote access), Crawlee, Playwright and
Trafilatura (reading the web: [WEB.md](WEB.md)).

## Better elsewhere

| Ours | Better option | Status |
|---|---|---|
| Furniture and tiles drawn by a language model | Art made by people (free CC0 packs), or an image model | **Reused**: a library of CC0 sprites, which the art director uses instead of or together with drawing. An image model is not tried yet. |
| `sandbox.py` as isolation | A real boundary (WSL2 or a container, e.g. `llm-sandbox`) | Needed before any job touches files, the network or real repos. Enough for today's pure functions. Agents' own scripts (`coding.py`) do run behind the operating system's limits. |

## Ours for now

| Part | Alternative | Why ours stays |
|---|---|---|
| Pipeline, manager, workers | Google ADK, other agent frameworks | Fixed steps, one model call each, no tool use. A framework adds dependencies and fixes none of our failures. |
| Agent messages (`store.py`) | A2A (Agent2Agent), NATS, `a2a-skill` | A2A connects agents from different makers over HTTP and NATS adds a server. Ours all share one PC and one SQLite file: 858 messages (157 KB) in 5 days, stored with the queue. Worth another look if agents ever run on several machines. |
| Queue (`store.py`) | Huey | The same small file also holds messages, memory and pauses, and jobs resume mid-way. |
| GPU sharing (`gpu.py`) | none found | Colony has to step aside for games and free the GPU's memory. |
| Keep-awake (`progress.awake`) | PowerToys Awake | About 20 lines, on only while Colony works. |
| Event log, reviewer rules | structlog, tracing tools | Plain JSON lines, read by free rules. |
| UI checks (`static/inspect.html`) | axe-core with Playwright | About 100 lines and no download; it covers size, contrast, labels and overflow. Worth switching when we need deeper accessibility checks. |
| Test writer (`testwriter.py`) | Pynguin, Hypothesis | Pynguin makes tests from finished code, so it would confirm its bugs. Hypothesis needs someone to write the properties; ours come from the spec. |
| `colony up` | A Windows service or Task Scheduler | Task Scheduler starts it at sign-in (`scripts/autostart.ps1`). Colony still watches its programs itself, as it also has to update them. |
| Prompt rewriting (`prompting.py`) | DSPy (MIPRO, GEPA) | GEPA has the same idea: look at the mistakes, rewrite, test. It wants the agents written as DSPy programs and runs in one go; ours runs in slices while idle, on the evals we have, and ends in a pull request. Worth another look if this finds too little. |
| Chats (`chats.py`, `static/chat.js`) | Open WebUI, LibreChat | They talk to one model. Ours has to show teams at work, plans, files and what is stopped, over the queue we have; about 500 lines and no new server or login. Their Markdown and model switching would be the reason to look again. |
| Settings experiments (`optimize.py`) | Optuna | A handful of settings to compare, not a search. |

## Tried and rejected

Nothing at the moment.

**Changed our mind: Ollama's schema mode for art data.** We first forced the shape of the raw
data (qwen3:14b) and got valid but blank walls and solid squares. What works is a schema for a
form with drawing steps and free cells, which code turns into data, with someone looking at the
result: see [MANAGEMENT.md](MANAGEMENT.md).

## Ideas from Meta's Muse, 2026-12-25

Muse is Meta's personal agent; Muse Code is their coding tool. Meta says little about how they work,
so most of this comes from other people's teardowns, not from Meta.

| Theirs | Here |
|---|---|
| Every side effect is logged before and after, so a stopped run goes on where it was | **Taken**: the front desk keeps the plan and finished steps |
| One lasting conversation instead of separate jobs | **Taken**: follow-ups |
| Handoffs as records, not talk ([one study](https://arxiv.org/abs/2610.34467), as reported: defects 1.9% to 0.9%) | **Taken**: each part of a request has one owner, a team or nobody |
| A goal is closed only by an audit against it | Had it: tests for code, a final check for requests |
| Several agents think side by side, then one answer | Had it for code: two models, independently. One GPU runs them in turn, so more would only cost time |
| Memory as plain files you can read and edit | Not yet: worth it once people come back with the same wishes |
| Observers that recall memory and skills before each step | No: each is an extra model call on every step |
| Scheduled jobs, and speaking up unasked | Not yet: a repeating request needs the user's go-ahead and a stop button first |
| A cloud computer with your accounts | No: accounts and purchases are ruled out here |

Sources: [Muse Code teardown](https://www.digitalapplied.com/blog/muse-code-deep-dive-fan-out-event-log-skills),
[Muse teardown](https://personalagentbench.com/agents/muse/),
[handoff losses](https://aihomebuilding.com/stories/muse-delegation-depth-handoff-loss-2026),
[stress test](https://blog.cygankiewicz.com/en/meta-muse-black-box-testing/),
[Meta on Muse Spark](https://ai.meta.com/blog/introducing-muse-spark-msl/).
