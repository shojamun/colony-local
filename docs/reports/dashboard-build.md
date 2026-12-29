# How the dashboard was built

The dashboard is Colony's first project, built mostly by its own agents. This report covers
who did what, what it cost, what went wrong, and what we changed because of it.

Run it with `uv run colony serve` and open http://127.0.0.1:8765/dashboard. The page shows a
floor with four rooms (workshop, management, system, breakroom). Every agent walks to the
station that matches what it is doing right now. While a game has the GPU, everyone goes to
the breakroom. A side panel shows the jobs and a live activity feed. The page polls
`/dashboard/scene` every 2 s, and each poll reads only the last 256 KB of the event log.

## Who did what

| Part | Built by | Size |
|---|---|---|
| Logic: `board`, `stations`, `route`, `feed`, `sprite` | Worker agents (local qwen3, through the queue) | 189 lines written, 220 after review |
| Job specs and acceptance tests (`projects/dashboard/jobs.py`) | Claude (system tier) | 5 jobs, 49 tests |
| Glue (`scene.py`), page (`static/index.html`), API routes, tests | Claude (system tier) | about 450 lines |

The split follows the ground rules: workers write project code in their sandbox, and only the
system tier changes Colony itself, through a reviewed PR. Before submitting, every acceptance
test was checked against a reference solution, so a failing job means the agent got it wrong,
not the test.

## The run

Five jobs were submitted with `colony submit` and drained by one `colony worker` on qwen3:8b.

| Job | Result | Model calls | What happened |
|---|---|---|---|
| stations | done, first try | 1 | |
| route | done, first try | 1 | BFS, correct on the first reply |
| sprite | done, first try | 1 | |
| board | done on attempt 3 | 8 | 8b had 2 syntax errors and kept failing one test. The manager retried with a hint, then switched to 14b, which got it in 2 rounds |
| feed | **failed**, sent to the user | 9 | Both 8b and 14b kept writing `seconds <= 5` where the spec says "under 5". The manager's triage did its job: hint, bigger model, then ask the user |

| | |
|---|---|
| Jobs | 4 / 5 done by agents. The 5th was a one-character fix, made in review |
| Local model calls | 22 (20 executor, 2 manager triage), 9,575 tokens out, 207 s of model time |
| Claude calls by Colony | 0 |
| Wall time | 28 min, of which 24 min was a GPU pause while a game ran. Active time was about 4 min |

## Review: what changed before merging

- **feed:** `<= 5` became `< 5`. That one fix makes all 23 of its tests pass.
- **route:** the agent's BFS was correct, but it stored a full copy of the path in every queue
  entry. That memory grows with grid size times path length. Review replaced it with a parent
  map and added a guard for an empty grid.
- **board:** it skips events that have no timestamp even when updating jobs, which is slightly
  stricter than the spec. That is harmless, because Colony's own events always carry one, so
  it was kept.
- **Repo standards:** the agents' code worked but did not meet the repo's lint and strict typing
  rules: 30 ruff findings (21 fixed automatically) and 5 mypy errors (missing type
  parameters). Review added the types and a docstring naming the model that wrote each module.
- Each adopted module still passes its original acceptance tests, run in the same sandbox the
  agents used (`tests/test_dashboard.py`).

## A bug in Colony this project found

The feed job's tests quote the text `"tester: 3 passed, 1 failed"`. The tester read its counts
with the first regex match anywhere in pytest's output, so when a traceback quoted that line,
the counts came from the quote. Worse, `ok` was computed from those counts: a test that quoted
"0 failed" could have turned a failing run into a pass. Counts now come only from pytest's
final summary line, and a run also needs exit code 0 to pass. There is a regression test for
it (`test_counts_come_from_the_summary_not_quoted_text`). The agents' feedback was not
affected, because they get the raw output, not the counts.

## Lessons

1. **Small, pure, fully specified jobs work.** The three simple jobs passed on the first reply.
   The two that failed had the most rules to follow: board had 10 activity mappings plus job
   rules, and feed had 10 templates plus boundaries.
2. **Off-by-one boundaries are the 8b and 14b models' blind spot.** Even with the failing
   assertion (`ago(5)` expected `5s ago`) in the feedback, six retries didn't fix it. Next
   time: state boundaries as examples in the spec ("5 -> '5s ago'"), not only in words.
3. **Triage works as designed.** Hint, then a bigger model, then the user. It spent 9 local
   calls and 0 Claude calls before giving up, which is the right order for the budget.
4. **Adopting agent code needs a review pass.** Code that passes its tests is not automatically
   up to the repo's standards. Next step: let the tester also run ruff and mypy in the sandbox,
   so agents get that feedback themselves.
