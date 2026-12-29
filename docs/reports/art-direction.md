# Round 3: can management direct the art?

The brief: make the dashboard look like a production-level game, with idle behaviour per
room, a better background, agents using the furniture while they work, cool colours, and a
dark, lamplit mood. Two things were tested:

- whether **management** (the manager and the best-practice reviewer) can direct that work
  through workers, with no Claude calls;
- whether the new **reporter** agent can write it up in the dashboard.

It follows [round 2](dashboard-game.md).

**Short answer: not yet.** The system tier built the engine and the default art, and that is
what you see now. Management's loop works end to end, but over three full runs it adopted
two pieces of art, and both were regressions. The failures are specific, and most are
already fixed (see the last section).

## What was built (system tier)

- **Renderer** (`static/index.html`):
  - tiled floors per room and brick walls with depth and contact shadows;
  - props sorted by depth with the agents;
  - real lighting: darkness tinted per room, with flickering pools cut out by lamps,
    machines and each agent's own small light, plus additive glow;
  - a vignette, and ambient particles per room (embers, dust, spores, drips).
- **Behaviour:**
  - **Idle:** agents wander between idle spots in their room, or go to the breakroom, and
    sit, read, sip, stretch, look around or pace.
  - **At work:** executors throw sparks at the workbench, test-bench screens scan, and
    triage scatters pages.
- **Art contract** (`dashboard/art.py`): everything visual is validated data in five slots
  (palette, tiles, props, decor, idle). It has defaults, cross-slot checks, a rule that no
  prop may cut off a station, and metrics for a critic. The page swaps in newly adopted art
  live, without a reload. The renderer never runs agent code.
- **Reporter** (`reporter.py`, a new management role that may write only reports):
  - exact facts from the log and store, plus a qwen3:14b narrative;
  - `colony report`;
  - the dashboard's **Journal**, which shows every report in full.
- **Planner** (`planner.py`, `colony direct`):
  - the manager writes a spec and a reference;
  - a separate call writes tests from the spec alone;
  - a gate checks the reference and tests in the sandbox, and checks the data against the
    contract;
  - workers build the job;
  - the reviewer adopts or keeps.

## The runs

| Run | Time | Proposals | Passed the gate | Worker builds done | Adopted |
|---|---|---|---|---|---|
| A (stopped: test bug) | 3 min | 3 | 0 | – | – |
| B (crashed: Windows path limit) | 1 min | 1 | 0 | – | – |
| 1 | 31 min | 23 | 5 | 3 of 5 | palette |
| 2 (stopped after round 1) | 22 min | 15 | 5 | 0 of 4 | – |
| 3 | 35 min | 21 | 6 | 1 of 6 | wall tile |

- **Calls:** about 160 management model calls (qwen3:14b) across all runs, about 80 minutes of
  model time. 0 Claude calls.
- **Gate rejections:** 33 of 48 rejections were tests and reference disagreeing. Contract
  breaks were 9, and the code check caught 2.

### What went wrong, in order of cost

1. **The reviewer can't see.** Both adoptions were regressions that scored 9 of 10.
   - **Run 1's palette:** greyscale walls and a white panel with black text (white speech
     bubbles). The contrast numbers went up, so it scored well.
   - **Run 3's wall:** flat grey stripes replacing the brick.

   A text-only qwen3:14b judging pixel art from numbers is the weakest link. Both were taken
   back out by the system tier and are kept in `var/art-run1/` and `var/art-run3/`.
2. **Tests and reference disagree.** The manager writes the reference, and a separate call
   writes tests from the spec alone. They kept disagreeing on details: how many colours,
   naming, and re-derived luminance maths that was wrong.
3. **Workers ran out of reply budget.** In run 3, all 9 build attempts in round 2 hit the
   executor's 1,024-token cap. Art modules are mostly data, so the cap cut every one off.
4. **Workers didn't know the contract.** Decor jobs invented rooms ("laboratory", "gallery")
   and idle jobs put spots outside rooms. The manager's tests never checked this, so the
   workers never heard about it.
5. **It is slow.** Each proposal takes about 90 s on qwen3:14b. Rejections dominate, so a
   two-round run takes 30-35 minutes.

## Fixed during the round

| Problem | Fix | Effect seen |
|---|---|---|
| Test writer re-derived colour maths | Told not to: Colony checks the contract itself | gate passes: 0 → 5 per run |
| Tests and reference disagree | One test rewrite on failure, showing the reference's actual output | 12 rewrites in run 3 |
| Workers unaware of the contract | The contract check runs as an extra acceptance test, and the contract is in the spec | contract breaks now reach the worker as feedback |
| Executor reply cap | Jobs carry a reply budget; art jobs get 3,500 tokens | not yet run |
| Reviewer fooled by contrast | Metrics now include grey count, saturation and hue families; the panel must stay dark | not enough: it still adopted the grey wall |
| Windows path limit | Gate scratch space moved to the temp folder | fixed |
| Reporter padded with praise and missed the outcome | Runs pass their purpose and outcome in; the prompt asks for causes, not praise | in run 3's report |

## What it suggests next

- **A reviewer that can see.** Render each candidate to a picture and judge the picture: a
  local vision model, or an occasional Claude review within the Pro budget. Without this,
  management should not adopt art on its own.
- **A resolver** that reads failures like the ones above (a cap cutting every reply off,
  invented room names) and fixes their cause instead of retrying. Most of this round's 80
  minutes went on failures a resolver would have caught after the first one.
- **Always-on efficiency tracking** of time and failure rate per stage, so a 33-of-48
  rejection rate is flagged during the run, not afterwards.

## Run 4: management as a team

The same goal and slots, now with squad leads, the stand-up, the resolver, efficiency and the
quality agent on duty. 36 minutes, 0 Claude calls.

| | Run 3 | Run 4 |
|---|---|---|
| Proposals / passed the gate | 21 / 6 | 19 / 6 |
| Worker builds done | 1 of 6 | 3 of 6 |
| Replies cut off | 9 (every round-2 build) | 2, both recovered by the raised budget |
| Regressions adopted | 1 (flat wall) | 0: the quality gate blocked 2 |
| Adopted | wall tile (reverted) | idle behaviour, round 2 |

- **The quality gate worked.** It kept the art in use twice: a round-1 idle set with fewer
  poses, and a round-2 palette with 11 grey colours (saturation 0.41 → 0.26). That palette is
  the same kind of grey that the text-only reviewer scored 9 of 10 in run 1.
- **The team talked.**
  - Squad leads posted 86 updates and explained all 6 builds, for example "ended failed
    after 1 attempt: import not allowed: random (3x)".
  - The manager got two stand-ups.
  - Efficiency raised 10 alerts while the run was going, for example "gate rejected 71%,
    top cause tests_vs_reference".
- **The resolver taught 6 rules** during the run, 4 of them in the contract's own words
  (for example "panel must be dark").
  - It **missed** the cause that cost the most: decor builds failed 5 times on `import
    random`. The failure classifier expected different wording from the sandbox's. Fixed
    after the run, and the rule is now learned. Workers start the next run with 8 lessons.
- **Still slow.** The gate still rejects about 70% of proposals, mostly tests that disagree
  with the manager's own reference. That is the main cost left, and efficiency flags it.
