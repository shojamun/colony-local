# Development workflow

One pipeline, used in two places:

1. **Building Colony itself**: you plus Claude Code sessions, and later the system-tier agents.
2. **Official coding work by agents**: executors and testers running on local models.

The pipeline borrows from three reputable skill packs. Each one owns the stages it is best at:

| Pack | Author | What we use it for |
|---|---|---|
| [gstack](https://github.com/garrytan/gstack) (MIT) | Garry Tan | Framing and plan review before code; diff review; QA |
| [pstack](https://github.com/cursor/plugins/tree/main/pstack) (MIT) | Lauren Tan, Cursor | Engineering principles; design, test-first and verification checks |
| [tstack](https://github.com/t3dotgg/tstack) (MIT) | Theo Browne | Filing PRs, taking over unfinished work, PR comments |

mstack was considered and left out: no project by that name has a clearly reputable author.

## Stages

| # | Stage | Exit check | gstack | pstack | tstack |
|---|---|---|---|---|---|
| 1 | Frame | Problem and success criteria written down | `/office-hours`, `/plan-ceo-review` | | |
| 2 | Plan | Architecture, data flow, edge cases, test plan | `/plan-eng-review` | `/architect`, foundational-thinking | |
| 3 | Build | Small commits, each one green | | `/tdd`, sequence-verifiable-units, laziness-protocol | |
| 4 | Prove | Lint, types, tests pass; real behavior checked | `/qa` | prove-it-works, `/blast-radius`, `/benchmark-checklist` | |
| 5 | Review | No open findings on the diff | `/review` | test-behavior-not-implementation | |
| 6 | Ship | PR open, CI green, human merges | | | `file-pr`, `leaving-pr-comments` |
| 7 | Learn | Repeated mistakes turned into code, lints or tests | `/retro` (later) | encode-lessons-in-structure | |

Small changes (a typo, a one-line fix) skip stages 1 and 2. Nothing skips 4 or 6.

## What we install, and what we don't

Efficiency first: every skill's description sits in every Claude session's context, and every
skill run spends Claude Pro budget.

- **gstack:** the default Core-10 only (about 2.2k tokens of passive context). Update check,
  second-model reviews and telemetry are switched off. Team mode, the browser download and the
  optional Claude hooks are not installed. Don't use `/gstack-ship`: it bumps VERSION/CHANGELOG
  and can push to `main`. tstack `file-pr` is our ship step. `/qa` works for the CLI and API.
  Browser QA needs `setup` re-run without `--no-browser`, which we'll do when the dashboard exists.
- **pstack:** its 24 principle skills plus `architect`, `tdd`, `blast-radius` and `benchmark-checklist`.
  These are all user-invoked only, so they cost nothing until used. We skip `/poteto-mode` for now:
  by default it routes work to Opus and Fable at high effort, which would burn the weekly limit.
- **tstack:** `file-pr`, `leaving-pr-comments`, `takeover`. We skip `modernize` and `catch-up`
  (they force-push, which our rules forbid), `babysit-pr` (the desktop app's Auto-fix covers it),
  and `council`/`sol-loop`/`full-send` (they need models from other providers).

## How the agents use it (phase 2+)

Local 4B–14B models can't follow multi-page skill files reliably, so agents don't load these
packs directly. Instead:

- The **control plane enforces the stages**: a task's state machine moves
  plan → build → prove → review → ship, and a stage can't be skipped. The tester role owns *prove*,
  the manager owns *review*, and system-tier agents own *ship* for system code.
- Each role gets a **short playbook** (a few hundred tokens) distilled from the stages above,
  with attribution, kept in `playbooks/` and tested in the live eval.
- The **best-practice researcher** keeps those playbooks current against the upstream packs.
- Executors run on OpenCode. gstack supports OpenCode as a host (`setup --host opencode`), so we
  can trial its full skills on the bigger local model once the benchmark says it's capable.
