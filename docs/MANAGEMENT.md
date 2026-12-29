# Management: planning and reporting

## The team, always on

`colony serve` keeps four agents running next to the API. They are code, not models (except
where noted), so watching costs nothing:

| Agent | Tier | Every | Does |
|---|---|---|---|
| Squad leads (`squad.py`) | management | tick | One per worker team. Says what the squad is on and whether it is on track, struggling or stuck; messages the manager when a squad struggles. |
| Efficiency (`efficiency.py`) | system | 1 min | Speed and failure rates per stage (jobs, tests, the planning gate, cut-off replies) over the last 30 min. Alerts management and the resolver while a run is going. |
| Resolver (`resolver.py`) | system (`log_reviewer`) | 1 min | Runs the log reviewer's rules, groups failures by cause (`failures.py`), and fixes a cause seen 3 times: a known cause gets its playbook lesson, anything else is escalated to the system tier. |
| Quality (`quality.py`) | management | 1 min | Checks every finished job against the stack principles (size, typed boundaries, no swallowed errors, no globals, no leftovers) and scores it. |

**Lessons** (`lessons.py`) are how fixes reach the agents that write code: short rules in the
store, added to their prompts. They are written by hand in the playbook, never by a model: the
ones a model wrote were wrong and stayed in every prompt. They change what agents are told,
never system code. The pipeline also raises an executor's reply budget by itself when
a reply is cut off.

The dashboard's **Team** panel shows all of it live (`GET /staff`), and the agents have desks
on the floor: a squad lead behind each bench, quality, the art director and the reporter in management.

## What each agent reads

| Agent | Reads |
|---|---|
| Squad leads | the last 2 hours of the log |
| Efficiency, resolver | the last 30 minutes of the log |
| Quality | the last 6 hours of the log, then each finished job's code |
| Manager | the stand-up (efficiency numbers and the notes sent to it), a picture of the floor, and one line per art slot |
| Art director, briefing | the order, a picture of the set it belongs to, what each tool can do, and the names in the library |
| Art director, reviewing | the order, a picture of the draft beside the art in use with the rest of the set below, and what it asked for last time |
| Researcher, finding art | the order and its brief, the names in the library, then a numbered picture of up to 12 of them |
| Researcher, on the web | the question, its facts so far, links on the pages it read, and the text of one page at a time ([WEB.md](WEB.md)) |
| Best-practice reviewer | a picture of both versions without being told which is new, their facts, and its past scores |
| Art workers | their assignment, every rule the gate checks, and the feedback on their last draft |
| Code workers | the lessons they need most often, in every job |
| Architecture review | two days of the log, notes to the system tier, experiments, the code, and what a researcher found on the web for up to 4 problems a day |

Agents read by time (`logs.read_since`), not by file size: one chatty agent once pushed
everything else out of view. `tests/test_awareness.py` fails when an agent listens for an event
that nothing sends.

## The reporter

`colony report` writes a report of everything in a time window (default: the last hour).
The dashboard's **Journal** shows every report in full and refreshes when a new one is written.

- **Facts** come from the event log and the task store, collected by code, so every number is
  exact. They cover every job with:
  - its result, attempts, the models used, and each round's tests and lint;
  - triage decisions, sandbox rejections, questions, and lint left over;
  - the tail of the last failing test output.
  
  Per model, the report gives calls, tokens and seconds, along with a timeline of notable
  moments.
- **The narrative** (summary, what went well and wrong, what to do next) is written by
  `gemma4:12b` from those facts only. If the model fails, the report still has every fact and
  says why the narrative is missing.
- **Where reports go:** `var/reports/run-*.json` (for the journal) and `.md`. The reporter
  role may write nowhere else (`policy.py`, tested).

## Management plans the work: `colony direct`

The dashboard's art is the project, and Colony works on it like a small company: the levels
above set direction, review and give feedback, and only workers draw.

```powershell
uv run colony direct --rounds 2                       # the default brief
uv run colony direct --goal "@brief.txt" --slots palette,decor
```

## The code tool

Every agent that asks a model can first write a Python script, see what it prints, and then
answer (`coding.py`). At most two scripts per request; most requests need none and cost one call
as before. Scripts can look at `events` (Colony's last 2 hours of log), `project` (its own source
code) and `picture` (the pixels of the picture the agent was shown). Every script and its output
is in the log as `code.ran`. Agents that are plain code already (squad leads, efficiency, resolver,
quality, UI inspector) make no model calls, so they have no use for it.

Six questions that need counting, asked of both local models (2026-12-23): 2 of 12 right without
the tool, 10 of 12 with it, 1 to 3 s each.

The offer shows both ways to reply, the answer's form and the script's. Shown only the script's,
the large model took that for the form it had to fill in, and wrote a script for 6 to 10 of 10
tasks that needed none, "what is 7 plus 5" and judging pictures included; no rewording fixed it.
Shown both, it wrote none for those and still used one for all 5 that needed it. On fresh tasks
the two models used one for 9 of 10 that needed it and 0 of 16 that didn't.

A script can compute and print, nothing else. Four things see to that, each on its own:

1. `sandbox.check_code` refuses it before it runs if it names anything else.
2. An audit hook in its process (`jail.py`) refuses files, network and programs.
3. The operating system: on Windows the process is low integrity, so it can't write to your
   files, and a job object stops a second process and caps memory at 512 MB. If this can't be
   set up, nothing runs.
4. It is stopped after 10 s.

It can't change Colony: that still takes the system tier and a PR.

**The world** has nine rooms. The workshop, management, system and break room are the art
contract's below: management furnishes them. The library (reports), observatory (plans), garden,
lobby (the front desk and requests) and gallery (pictures made for requests, trophies) are the
wing: fixed data in `src/colony/floor/world.py` and `wing.py`. The page's engine is
`dashboard/static/world.js`; what happens when someone clicks, walks or pets the cat is `play.js`.
Clicking an agent looks over their shoulder: what they are on, the text they are writing right now,
and the last things they did (`dashboard/peek.py`, from the event log and the request's live text).
A new kind of furniture needs a drawing in `wing.py`, a place in `world.py` and a line in `USES`
in `play.js`; `tests/test_world.py` checks that all three fit.

**The art contract** (`src/colony/floor/art.py`): how the four rooms look is plain data in
five slots, each with rules the renderer relies on.

| Slot | What it holds |
|---|---|
| `palette` | Named colours. Rules: the void is near black, text on panels is readable, lights are bright. |
| `tiles` | A 14x14 pixel floor tile per room, and the wall. |
| `props` | Pixel sprites, with the light each one gives off. |
| `decor` | Where props stand, ambient particles per room, darkness and tints. Props may never block a station or a door, or cut anything off. |
| `idle` | What agents do when idle in each room, and how they use furniture while they work. |

The renderer never runs agent code: it only draws this data.

**Each round:**

| Step | Who | What |
|---|---|---|
| Stand-up | code | The efficiency numbers and alerts, and the notes sent to the manager. |
| Strategy | manager | A theme, and an assignment (objective, done when) for up to three parts. It sees the floor and one line per slot, never the drawings' details. |
| Brief | art director | For a tile or a prop: picks find, draw or both, and says what it should be made of. Other parts are always drawn. |
| Draft | researcher, executor | The researcher picks from the library and code fits its size and colours. The executor fills in a form (`art_forms.py`): drawing steps, free cells and real colour names. Code turns the result into art data. |
| Gate | code | The art contract, and nothing may get worse than the art in use (greys, saturation, hues, tile texture, lights per room, particles, poses). The worker is told every one of these rules beforehand, with the numbers the gate uses. Up to 5 drafts. |
| Blind look | tester | A prop, shown without saying what it should be: what does it look like? If the right name isn't among three guesses, twice, it goes back. |
| Review | art director | Does the draft do what was asked, is it clean, and is it recognisable and one of the set? Sends it back with feedback, at most twice, or sends it up. Its one-line report goes to the manager. |
| Decision | best-practice reviewer | Is it better than the art in use? Judged blind, in both orders; the new version has to win both. Adopted art goes to `var/art/<slot>.json` and is on the open dashboard within a second. |

The reporter writes the plan up at the end. A stopped plan resumes at the assignment it was on.

**Why it works this way** (measured 2026-12-23):

- **Forms, not code.** Asked for a Python module, a spec and tests, the models got 2 of 72 plans
  for tiles, props and decor past the gate. With forms 22 of 25 drafts passed at the first try,
  in 5 to 19 s each. The complete rules alone, still as text, helped little: 1 of 9.
- **Pictures, not data.** Shown a picture, the model picked the better of two drawings 40 of 46
  times; from the data, 33 of 46.
- **A blind reviewer.** Told which version was the candidate, it preferred "the candidate" both
  ways round in 4 of 15 pairs, so its verdict there meant nothing. Blind, a new version has to
  win from the left and from the right.
- **Requests come from a list.** The manager and the art director pick what a request is about and which
  change they want from what that part can really do. In free words they ordered light spilling
  onto the floor from a prop, and gradients from a palette, and sent every draft back for it.
- **Every drawing step says what it draws.** With numbers alone, 4 of 12 tile drawings were one
  box repeated 20 to 30 times. Named first ("top left plate"), none of 8 were.
- **Floors stay dark by rule** (`quality.TILE_LIGHT`): the reviewer likes contrast, and once
  preferred a grid of light blocks.
- **Drawing alone wasn't good enough.** In two trial rounds every rule was met, yet none of 10
  assignments beat the art in use: a model drawing with rectangles was the limit. So the team can
  now also use art made by people.
- **Nobody who knows the name can judge the shape.** Told "this is a workbench", the art director
  and the blind reviewer scored what looks like an oven 8.5, against 6 for the real one. Asked
  what it is, the model knew 12 of our 14 props and let 1 of 7 impostors through.
- **Every choice on a form is in its prompt** (`desk.choices`). A model that isn't told them starts
  a word of its own and is forced into whichever choice begins the same: "an orange box" became
  "anvil" for nearly everything it was shown. The manager had 40 such choices.
- **Drawing on found art is held back by code**: at most 30% of it may be covered. Asked in words
  to leave it visible, the artist still laid flat slabs over half of a stone floor.
- **One job per level.** Rules are for code, "is this what I asked for" for the art
  director, "is it
  better" for the reviewer. No one repeats another's check.

## The art team works for anyone

`src/colony/studio/` is the art team: director, researcher and artist. It knows nothing about
Colony. Colony's dashboard is one client (`art_tools.py`); a test keeps it that way. Order from
any project with:

```
colony art "a treasure chest for a pirate game" --size 32x32 --look "sunny, worn pixel art"
```

`--palette wood=#6b4a2f,glow=#58d8ff` sets colours, `--kind tile` asks for something that
repeats, `--tool` overrules the director. You get a see-through PNG, a large preview, and a JSON
file with the review and where the art came from.

| Tool | Good for | Can't |
|---|---|---|
| find | real materials, recognisable objects, one colour repainted | change shapes, or make what the library lacks |
| draw | simple things, or exactly what you describe | fine detail, curves, shading |
| both | a found object that needs something of yours | a plain material: find that alone |

**The library** (`library.json`) lists its sprites, each checked by eye, from Dungeon Crawl Stone Soup,
Kenney and Daniel Cook, all CC0 (free for any use). It is pinned to one version of one GitHub
repository, and each file is fetched once, when first looked at. A licence label alone proves
nothing: one repository labelled CC0 held Minecraft's textures. So the list only grows by a
reviewed PR. Sites that ask AI agents to stay out (OpenGameArt, kenney.nl) are not used.

To undo management's art, delete files in `var/art/`; any slot without a file uses the
system tier's defaults.
