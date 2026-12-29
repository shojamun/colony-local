# Phase 2 report: executor + tester on toy jobs

## Result

qwen3:8b (thinking off) finished **6 of 6 jobs, 5 on the first try**, with about 1,000 output
tokens in total (≈170 per job). No Claude calls.

| Job | Rounds | What happened |
|---|---|---|
| fizzbuzz | 1 | passed (2 tests) |
| roman numerals | 1 | passed (12 tests) |
| balanced brackets | 1 | passed (2 tests) |
| merge intervals | 1 | passed (2 tests) |
| run-length encoding | 2 | first version decoded `z12` as `zz` (read one digit of the count). The tester sent back `assert 'zz' == 'zzzzzzzzzzzz'`, and the second version passed all 3 tests |
| word frequency | 1 | passed (2 tests) |

Reproduce: `uv run python scripts/run_toy.py --model qwen3:8b`. Reports land in `var/reports/`.

## How it works

```
job spec ─► BUILD (executor, qwen3:8b) ─► sandbox check ─► PROVE (tester, pytest) ─► DONE
                ▲                              │ rejected              │ failed
                └──────── feedback ◄───────────┴───────────────────────┘   (max 3 rounds → FAILED)
```

- **Executor**: one model call per round. It gets a ~150-token playbook, the spec and, on retry,
  the real failure. It returns one module.
- **Sandbox** (`sandbox.py`): rejects code before it runs if it uses imports outside a short
  allowlist, `open`/`eval`/`exec`/`getattr`, or dunder access. Tests run in a subprocess with a
  timeout, a scrubbed environment (no tokens inherited) and isolated mode.
- **Tester**: deterministic, with no model. It writes the job's acceptance tests (the executor
  never sees them) and runs pytest. Feedback is pytest's own expected-vs-actual output.
- **Pipeline** (`pipeline.py`): a stage machine that refuses illegal moves (you can't reach DONE
  without passing PROVE). Each stage is a task in the queue and every step is an event in the
  log, so `colony health` and the log reviewer see agent work like everything else.

Workflow stages used (docs/WORKFLOW.md): build with small verifiable units, prove on the real
artifact (pstack prove-it-works), and the tester built as a lever rather than a model
(pstack build-the-lever).

## What we learned

1. **The 8B model is good enough for small pure functions.** No need to try other models yet.
   Compare a coding-specialist model when jobs get harder (multi-file, real repos).
2. **Deterministic testing beats a model tester.** It's free and exact, and its feedback fixed
   the one bug in a single retry. Save model calls for writing code.
3. **The GPU is shared with your games.** This run took 877 s instead of about 10 s because
   Final Fantasy XIV was using ~92% of the GPU. Model calls dropped from ~0.1 s to 75–140 s.
   Running all the time means sharing the GPU politely. **First efficiency-agent job: detect
   GPU contention (another process's 3D engine use) and pause or slow the queue until it clears.**
4. **Windows console encoding** broke the report print (fixed). It's the kind of bug the log
   reviewer should flag automatically from a crash event.

## Not done yet / next

- The sandbox is static checks plus a subprocess, not isolation. **Containers come before any
  job that touches files, network or real repos.**
- Workers run inline. Next comes long-running worker processes pulling from the queue.
- Phase 3: the manager (reviews results, answers worker questions) and the GPU-yield behavior
  for the efficiency agent.

## Follow-up: pausing for games (`gpu.py`)

Done. Every 15 s the control plane reads Windows' per-app GPU counters (the same numbers Task
Manager shows), ignoring Ollama itself. Two busy readings in a row (≥25%) pause model work and
unload our model from VRAM; it resumes after 60 s clear. A single busy reading only delays the
next call, so it doesn't unload anything (a reload costs ~17 s). State shows in `colony health`
under `gpu`, with `gpu.yield` / `gpu.resume` in the event log. Turn it off with `COLONY_GPU_YIELD=0`.

Live check with FFXIV running: detected `ffxiv_dx11` at 92%, paused, unloaded qwen3:8b, and VRAM
in use dropped from 10.4 GB to 4.9 GB.
