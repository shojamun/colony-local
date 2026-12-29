# Local model choice

Hardware: RTX 4070 Super, 12 GB VRAM. Ollama 0.40, default 4k context.

## Benchmark, 2026-12-18

`uv run python scripts/benchmark.py qwen3:4b qwen3:8b qwen3:14b --repeats 3 --think off`.
That's 5 worker-style cases (JSON output, arithmetic, classification, extraction, exact
instruction), 15 runs per model, temperature 0, with the worker system prompt.

| Model | Pass | Hit token limit | p50 latency (loaded) | Generation speed | Load time | VRAM |
|---|---|---|---|---|---|---|
| qwen3:4b | 0% | 6 / 15 | 1.6 s | 145 tok/s | — | 3.2 GB |
| **qwen3:8b** | **100%** | 0 | **68 ms** | **108 tok/s** | 17 s | not measured (5.2 GB file) |
| qwen3:14b | 80% | 0 | 108 ms | 64 tok/s | 29 s | 9.7 GB |

What explains each result:

- **4B:** ignores `think: false` and narrates its reasoning in the answer, so every case fails
  and some run out of tokens. The Ollama `qwen3:4b` tag behaves as thinking-only.
- **14B:** one real miss, repeated 3 times. Asked for the error code, it answers `4821` instead of `ERR-4821`.
- **Speed** is Ollama's own generation time. The first benchmark divided by wall-clock time
  including a 14 s model load, which made 4B look slower than 14B. Fixed.

Limits: 5 cases is a smoke test, not a capability ranking. All runs gave identical results
(temperature 0), so there's no run-to-run spread to report.

## Comparison on real work, 2026-12-23

Three models on Colony's own work: recent real jobs (finished and failed ones, at most 2
rounds each), art proposals through the real gate (one try each), and reviews of 7 pairs in
which one side was made plainly worse, shown both ways round. Thinking off. The second round
used 32 jobs the first hadn't, for the two closest models, and twice the length limit for planning.

| Work | qwen3:14b | **gemma4:12b** | qwen3.5:9b |
|---|---|---|---|
| Jobs built, round 1 | 19 / 30 | **23 / 30** | 18 / 30 |
| Jobs built, round 2 (new jobs) | 17 / 32 | **23 / 32** | not run |
| Built at the first try, both rounds | **26 / 62** | 18 / 62 | 14 / 30 |
| Time building, both rounds | 30.7 min | **22.6 min** | 16.4 min (round 1 only) |
| Proposals the gate accepted, both rounds | 15 / 40 | 14 / 40 | 7 / 40 |
| Time proposing, both rounds | 26.2 min | **14.5 min** | 31.9 min |
| Reviews that preferred the better side | 13 / 14 | 12 / 14 | 12 / 14 |
| GPU memory with an 8192-token context (`nvidia-smi`) | 10.2 GB | 9.3 GB | 6.8 GB |

- **gemma4:12b replaced qwen3:14b.** The rule was set before round 2: more of the new jobs
  built, a gap over both rounds unlikely to be chance, and no worse at planning. Gemma alone
  built 12 of the jobs and qwen3:14b alone built 2 (sign test, p = 0.013; round 2 by itself:
  7 against 1, p = 0.07).
- **The gain is in idle and palette jobs** (30 / 30 against 21 / 30). Decor, props, tiles and
  code jobs were too close or too few to tell apart.
- **Gemma needs its second try more often.** Don't cut the rounds to one.
- **Gemma favours a new idle design:** both reviews it got wrong preferred a candidate with
  beats removed. The code checks still apply, but watch idle reviews.
- **Length limits had been tuned to qwen3.** At the old ones, 19 of qwen3.5's 40 planning
  replies and 6 of Gemma's were cut off, and none of qwen3's; doubled, 5 and 2. Look for
  `truncated` before judging a new model.
- **No model could plan tiles or props** (0 of 48), and decor was 2 of 24. A better model of this
  size doesn't fix that, and it was the instructions: with forms to fill in, Gemma got 22 of 25
  drafts past the same rules at the first try ([MANAGEMENT.md](MANAGEMENT.md)).
- `qwen3:8b` was kept for jobs on the queue until 2026-12-25: 100% on the benchmark above, and the
  fastest to answer. On 12 real jobs it finished 9 in 8.2 min; qwen3:14b finished 12 in 4.9 min
  and replaced it.
- **Ollama 0.40's `/api/ps` size is wrong for Gemma** (1.5 GB). Measure with `nvidia-smi`.

Not tried: `nemotron-3.5-decision` (7.2-8.9 GB), which answers yes/no and scores with
probabilities. It might suit the reviews, where 29 of 50 were ties.

To compare another model: pull it, run the benchmark above, and let the settings experiments run it
on real jobs. If it wins, change `WORKER_MODEL` or `SMART_MODEL` in `src/colony/models.py`;
the experiments then start over against the new model by themselves.

## First decision (2026-12-18)

Kept for its reasons; `src/colony/models.py` has what is used now.

- **All worker roles (researcher, executor, tester) and the log reviewer's explanations: `qwen3:8b`,
  thinking off.** It's the only model that passed every case, and it's the fastest one that can follow instructions.
- **Keep one model resident.** 8B and 14B together (≈16 GB) don't fit in 12 GB, and every swap
  costs 17–29 s of loading. Swapping per task would waste more time than the bigger model saves.
- **Manager: start on `qwen3:8b` too.** Try `qwen3:14b` (thinking on) only for batched
  management work, once management evals exist to show it's worth the swap.
- **`qwen3:4b`: not used.** It could be retried with an instruct (non-thinking) build.

Re-run the benchmark whenever a model, prompt or Ollama version changes. The
live test (`COLONY_LIVE=1`; model: `COLONY_LIVE_MODEL`, default `qwen3:8b`) guards against regressions.
