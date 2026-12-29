# Round 2: making the dashboard a game

The second dashboard project: animations, progression and real-time tracking. This was also
the first project with three workers running in parallel. It follows
[round 1](dashboard-build.md).

## What changed on screen

- **Real time.** The page subscribes to `/dashboard/stream` (server-sent events) instead of
  polling every 2 s. A new event reaches the page within about 250 ms. The log is re-read only
  when its size changes, and only new bytes are read.
- **One team per worker.** Every running worker gets its own executor and tester (numbered
  and hat-coloured) with its own bench and test bench. A worker leaves the floor when it
  stops, or after 10 minutes of silence if it crashed. Team numbers follow join order and are
  reused.
- **Animation.**
  - Walk cycles and idle bobbing.
  - Eased movement between tiles.
  - Characters face the way they walk.
  - The test bench screen blinks while tests run.
  - An executor hops when its job is done, with a confetti burst; a failed job gives smoke.
  - Speech bubbles show real activity ("writing roman numerals", "2 passed, 0 failed", the
    actual question asked).
- **Progression.**
  - XP and levels per worker (job done +100, passing tests +10, clean lint +20).
  - Six achievements, with a pop-up when one unlocks.
  - An activity sparkline for the last 30 minutes.
  - Live per-worker counters: calls, tokens, model time, tests, done, failed.

## Who did what

| Part | Built by |
|---|---|
| `easing`, `walk`, `particles`, `xp`, `stats`, `achievements`, `timeline` | Worker agents, 3 in parallel through the queue |
| `bubble` | The system tier, after the agents failed it |
| Specs and acceptance tests (`projects/dashboard/game_jobs.py`, 65 tests) | The system tier |
| Glue (`scene.py`), page, stream, worker tagging, presence | The system tier |

The agents' modules run on the server. The page gets their output as data: sprite frames,
sampled easing curves, precomputed particle frames, and XP and stats numbers in every update.

## The run

Eight jobs were drained by three `colony worker --drain` processes on qwen3:8b. The manager
escalated to qwen3:14b where needed.

| Job | Result | Notes |
|---|---|---|
| easing, particles, walk, achievements, timeline | done, first attempt | walk and achievements kept 1 and 4 lint issues |
| xp, stats | done on attempt 3 | hint, then 14b; both came out lint-clean |
| bubble | **failed** | 8b kept importing `textwrap` (not allowed, and the playbook says so); 14b put every word on its own line |

| | Round 1 | Round 2 |
|---|---|---|
| Workers | 1 | 3 |
| Jobs done by agents | 4 / 5 | 7 / 8 |
| Time | about 4 min active for 5 jobs | 200 s for 8 jobs |
| Local model calls | 22 | 39 (28 on 8b, 8 on 14b, 3 manager) |
| Claude calls by Colony | 0 | 0 |
| Lint and type issues left in adopted code | 35 in 4 modules | 6 in 7 modules |

That is roughly twice the jobs per minute. The jobs differ between rounds, though, so treat it
as a rough number. Ollama ran at its default of one request at a time, so the three workers
overlapped testing, linting and waiting, but not generation itself.

## Review: what changed before merging

- **achievements:** a second streak of five done jobs listed "streak-5" twice. The acceptance
  tests didn't cover two streaks; there is now a regression test.
- **Lint:** the 6 leftover issues were nested `if`s that ruff only fixes with "unsafe" fixes,
  plus 2 missing type parameters.
- Each module still passes its original acceptance tests in the sandbox (`tests/test_dashboard.py`).

## Bugs in Colony this project found

1. **Lost events.** On Windows, append mode seeks to the end and then writes, so two processes
   can write at the same offset and one line silently replaces the other. A test with 4
   processes writing 400 events each kept only 1263 of 1600 events. Appends now hold a
   cross-process lock (a byte lock in `events.jsonl.lock`). This was already possible with
   `serve` and one worker; three workers would have made it common.
2. **Workers never left the floor.** Each worker process is a new identity, so the first
   version grew a new team every run. Drain mode now emits `worker.started` and
   `worker.stopped` too, and the floor shows only running workers.
3. **A page script syntax error** reached the browser. A test now extracts the page's script
   and checks it with `node --check` (skipped where Node isn't installed).

## Lessons

1. **Worked examples in specs helped.** No job failed on a boundary this time (round 1's feed
   job failed on one).
2. **The sandbox allowlist is a real constraint for the 8b model.** It ignored the import rule
   three times in a row. Next: when the sandbox rejects an import, the feedback should name
   the allowed modules and suggest the stdlib equivalent, instead of only saying no.
3. **More workers need more than one GPU request at a time to pay off fully.** Setting
   `OLLAMA_NUM_PARALLEL=3` would let the three workers generate at once on qwen3:8b (about
   5 GB plus three contexts fits in 12 GB). It would not fit while a worker is on qwen3:14b.
