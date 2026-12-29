# Workers on the queue

Jobs go into the SQLite queue. A worker process claims one, runs it under the manager
(build, prove, triage on failure), and records the result. Several workers can run at once
because claims are atomic.

## Use it

```powershell
uv run colony submit job.json      # or: uv run colony submit --toy
uv run colony worker               # runs until Ctrl+C (first stops after the current job)
uv run colony worker --drain       # stop when the queue is empty
uv run colony inbox                # questions the manager passed to you
```

A job file holds `name`, `module`, `spec`, `tests` and optionally `priority`. The same body
can be sent to `POST /jobs`; `GET /inbox` lists open questions.

## How a job runs

1. The worker claims a `manager` task and renews its lease every 30 s while it works, so a slow
   model call or a GPU pause never lets another worker take the job.
2. `run_managed_job` builds, tests and, on failure, lets the manager triage: retry with a hint,
   retry on the bigger model, or ask you.
3. The executor may reply `QUESTION: ...` if the spec leaves out something that changes the code.
   The manager answers it (ground rule, precedent, local model). If it is a matter of your
   preference, the job is marked **blocked** and the question shows up in `colony inbox`.
4. If the worker crashes, the task is put back on the queue. A job that fails after triage is
   recorded as failed, not retried forever.

Subtasks (each build and test round) are stored with the job's task as their parent, and
each step starts as already running, so a worker can never take some other queued task by mistake.

## Live run (2026-12-18, qwen3:8b, RTX 4070 Super)

Six toy jobs were submitted and drained by `colony worker --drain`.

| | |
|---|---|
| Jobs done | 6 / 6, all on the first attempt (2 needed a second round after a failing test) |
| Questions asked | 0 (the toy specs are complete, as they should be) |
| Errors, lost leases | 0 |
| Active time | about 80 s: 4 jobs in 16 s, then 2 jobs in 35 s |
| Wall time | 132 min, because a game started at 12:16 and the GPU gate paused work for 2 h 11 m |

The pause is the gate working as designed. The live run confirmed for the first time that work
resumes on its own after a game, and that the job's lease held through a 2-hour pause.

## Lint in the sandbox

After the executor writes a module, the tester first applies ruff's safe fixes and formatting
(no model call, and undone if the result would fail the sandbox's code check), then runs the
tests. Once the tests pass, it runs the repo's ruff rules and strict mypy. Anything left goes
back to the executor as feedback, in the same round budget as failing tests.

- Correctness is the gate; lint is not. A job whose tests pass is DONE even if issues remain
  when it runs out of rounds, and the leftovers are listed in its summary (`lint_issues`).
- Lint feedback never makes a result worse. If a lint retry breaks the tests and the rounds run
  out, the last version that passed is put back.
- mypy's cache makes a check take 0.4 s instead of 3.5 s. It trusts a module whose
  whole-second mtime and size haven't changed, so each worker process has its own cache and
  stamps the module with an mtime that only goes up. That way a same-size rewrite is never
  checked as the old file. A test caught this: the first version failed it 3 times in 5.

Live, on the five dashboard jobs: 35 lint and type issues were left in the passing modules
without lint feedback, and 6 with it. That cost 4 extra model calls. Two modules came out
clean. The board job's lint retry broke its tests twice, and the job finished with the version
that had passed.
