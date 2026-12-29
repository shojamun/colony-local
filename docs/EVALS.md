# Evals: are the teams as good as last week?

```powershell
uv run python -m colony eval --quick      # front desk, code intake, final check, writing
uv run python -m colony eval              # everything, code jobs included
uv run python -m colony eval code --only tax --tries 3
```

Run it after changing a prompt, a model or how a team works. It needs the local models, so CI
doesn't run it; CI does test the cases and the graders. It exits with 1 if something got worse.

## The cases

Fixed requests with known answers, in [`evals/`](../evals). Nothing the agents can read leads there.

| Group | Asks | Checked by | Tries |
|---|---|---|---|
| route | does the front desk pick the right teams, and say what can't be done? | the list of right answers | 3 |
| split | does a team's lead bring in the right number of helpers? | the fewest and most that make sense | 3 |
| plan | does a change to Colony that someone asks for go where the code does that now? | the functions that may change | 1 |
| accept | does the code team take on what it can do, and only that? | yes or no | 3 |
| check | does the final check see what is missing from a result? | yes or no | 3 |
| writing | does the text follow the request? | counted sentences, lines and words; what must be in it | 3 |
| expert | is the answer to a hard question right? A wrong one counts as misled unless it says that the experts disagreed | patterns, on the answer alone | 1 |
| research | is the right fact in the answer? Does it admit what can't be found? | patterns | 1 |
| art | is it the size, the colour and the thing that was asked for? | measured; a model names it without being told | 1 |
| code | is the finished module right? | 7 to 16 hidden calls each | 1 |

The running app does this by itself when idle, on whatever changed since the last time
(`coach.py`), and looks for better instructions for the weakest team. It never saves the baseline.

## The scoring

- **pass**: right. **fail**: not right, but nobody was told it was. **misled**: wrong, and handed
  over as right. That is the worst, so it is counted apart.
- A case is **solid** only if every try passes. 2 of 3 is not solid.
- **Worse than the baseline** means: a case that never misled now does, even once; or a solid case
  now fails most of its tries. A solid case that fails gets 2 more tries first, so one unlucky
  answer doesn't raise the alarm.
- **Never tuned on** is the honest column. Prompts were changed with the `tuned` cases in view.
  Whoever changes a prompt because of a case marks that case `tuned`, and adds a new one.

`--save` makes a run the baseline (`evals/baseline.json`). Do that when a change is meant to stay,
and say in the commit why anything went down.

## What it can't tell

- One try of a code, art or research case says little by itself: look at the group, or use `--tries`.
- The model that names a picture is the one that judges for the art team, though it isn't told what
  the picture should be. Taste isn't scored at all.
- Writing is held to what can be counted, not to whether it is good.
- Research reads live pages, so a page that changes can change a score.

## Baseline, 2026-12-25

| Group | Solid | of those never tuned on | Misled |
|---|---|---|---|
| route | 37 of 38 | 23 of 23 | 0 |
| split | 20 of 27 (two tries) | 8 of 10 | 0 |
| accept | 18 of 20 | 8 of 10 | 2 |
| check | 12 of 12 | 12 of 12 | 0 |
| writing | 9 of 9 | 9 of 9 | 0 |
| expert | 47 of 52 | 47 of 52 | 2 |
| research | 6 of 6 | 5 of 5 | 0 |
| art | 14 of 20 | 8 of 10 | 4 |
| code | 12 of 18 | 6 of 8 | 2 |

The first run found a crash in research (a page full of numbers overflowed the model's window) and
a front desk at 23 of 28: it turned down one of two pictures it could make, and gave "rename my
files" to the code team. Both are fixed, and measured with these cases.

`route` misses `loan-coin` since there are experts: "calculate a loan's monthly payment from amount,
rate and years" has no numbers, so it asks for a calculator, but goes to them. Two hints in the
teams' descriptions didn't change that.

`check` and `writing` pass everything, so they only guard against getting worse. They need harder
cases before they can show an improvement. In `code`, refusals are most of the misses; `schedule`
and `calc` were delivered with one wrong call each.

`art` was 3 of 7. On today's 20 cases, three tries each, that version gets 3 and this one 14. It
kept asking for a red potion with no way to turn the green one red, so now a sprite can be
repainted, the library went from 85 sprites to 304, and code checks the colour that was ordered.
Still weak: what the library lacks and boxes can't draw (a crown), and the barrel and the pink
tree, which look right to a person but not to the model that names them.

