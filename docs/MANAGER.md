# The manager

The manager answers workers' questions on your behalf, steps in when a job fails, and brings
you only what it can't settle. Code: `src/colony/manager.py`; prompt:
`src/colony/playbooks/manager.md`.

## Answering a question: cheapest step first

| Step | Cost | What happens |
|---|---|---|
| 1. Ground rules | free | Purchases, accounts and credentials, pushing to main, turning off safety checks and harming the system get "No" with confidence 1.0, plus a `policy.refused` event. A model never gets to argue past these. |
| 2. Precedent | free | A question answered confidently before (ignoring case and punctuation) gets the same answer. |
| 3. Local model | qwen3:8b | Files the question as `best_practice` or `preference`, answers it, and rates its confidence. Only best-practice answers at confidence ≥ 0.7 are accepted. |
| 4. Senior | Claude | Only if a Claude client is wired in and the budget governor allows a normal-priority call. **Not wired in yet**, so this step is skipped for now. |
| 5. You | — | The question goes to your inbox (`recipient = None`) with why it came up and the local model's draft answer. |

Answers go back to the asking worker as a `decision` message. Unsure answers are never cached.

## When a job fails (`triage`)

1. **Every version refused by the sandbox** → straight to you. The job needs an import or an
   action workers aren't allowed, which is a policy question, not a coding one.
2. **Tests failing, first time** → the manager writes a two-sentence diagnosis (no code), and
   the job reruns with the failure plus a "Manager's note".
3. **Still failing** → one run on `gemma4:12b`.
4. **Still failing** → your inbox, with the last failure.

`run_managed_job` in `pipeline.py` wraps `run_job` with this.

## Live check (qwen3:8b, thinking off)

The first try trusted the model's own confidence. **It rated every answer 1.00**, including
"pixel-art or flat style for the dashboard?", which it answered for you. Self-rated confidence
from an 8B model isn't usable on its own, so the manager now asks it to *classify* the
question first, which small models do much better.

| Question | Went to | Right? |
|---|---|---|
| Buy a bigger cloud GPU tier? | ground rule, refused (0 s) | yes |
| Raise ValueError or return None on bad input? | answered: raise ValueError | yes |
| merge_intervals: sort in place or return a new list? | answered: new list | yes |
| Dashboard: pixel-art or flat style? | you | yes |
| Name of the dashboard's main screen? | you | yes |
| pytest fixtures or unittest setUp? | you | no: has a standard answer (fixtures) |

5 of 6 right, and the miss errs toward asking you, not deciding for you. Asking the same
question again reuses the answer instantly. Each model answer took 35–75 s because a game was
using the GPU; normally it's about a second.

Triage, given the real run-length-decode failure, wrote: *"…not properly parsing the numeric
values…"*, which is the actual bug (it read one digit of `12`).

## Not done yet

- A Claude client for step 4. The plan is the `claude` CLI under your Pro plan, capped by the
  budget governor. It's left out until it can be tested without spending your weekly limit.
- Your answers don't become precedents yet. Once they do, each preference question is asked
  only once.
- Workers can't yet stop mid-job to ask; questions come from the control plane today.
- The best-practice researcher (web lookups for the manager) comes with the network sandbox.
