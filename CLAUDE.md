# Colony: rules for Claude sessions in this repo

Efficiency is the #1 design priority. Testing and validation is the #1 process priority.
Full workflow: [docs/WORKFLOW.md](docs/WORKFLOW.md).

## Hard rules

- Never push to `main`, force-push, rebase a pushed branch, or delete remote branches.
  Work on a branch, open a PR, merge only after CI is green. Bring `main` in by merging it.
- Only system-tier roles (`log_reviewer`, `efficiency`) may change system code, and only via
  PRs. Ground rules live in `src/colony/policy.py`. Change them only with tests.
- No purchases, accounts or credentials. Nothing that can harm the host machine.
- Claude calls are scarce (Pro plan). Do bulk work in scripts or local models, not in Claude turns.

## Every change goes through these stages

1. **Frame**: gstack `/office-hours` for a new idea, `/plan-eng-review` for a non-trivial change.
2. **Design**: pstack `/architect` before code that crosses a module boundary.
3. **Build**: small, verifiable commits (failing test first for bugs, pstack `/tdd`).
4. **Prove**: `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q`.
   For risky diffs, pstack `/blast-radius`. For performance numbers, `/benchmark-checklist`.
5. **Review**: gstack `/review` on the diff.
6. **Ship**: tstack `file-pr` (lead with the problem, include Verification). CI must pass.
   Not gstack `/gstack-ship`: it can push to `main`.

## Principles (pstack), short form

Before building, look for something that already does it better
([docs/BUILD-OR-REUSE.md](docs/BUILD-OR-REUSE.md)). Smallest change that solves it. Subtract before you add. Get the data shape right first.
Validate at boundaries, trust types inside. Make operations idempotent. Fix root causes, not
symptoms. Prove it works on the real artifact. Test behavior, not implementation. Encode
repeated lessons as code, lints or tests, not more prose. Explain any number before acting on it.

## Local dev on Windows

Smart App Control blocks unsigned binaries. Use the python.org Python and pure-Python mypy
(already configured in `pyproject.toml`). Enable the push guard: `git config core.hooksPath .githooks`.
