# Hard requests: what defeated Colony, and how it copes

The example is "every so often an agent walks to a picture frame and changes the picture, with an
animation". It needs several things to work together over time, and code that is wrong gives no
error: the floor runs on, and nothing happens. Between 26 and 27 December 2026 Colony tried it six
times for real, wrote 73 drafts that were sent back, and put nothing on the floor.

## What was weak

Counted in `var/logs/events.jsonl` (`builder.sent_back` and `builder.replanned` of `asked-` plans).

| # | Weakness | How often | What is done about it |
|---|---|---|---|
| 1 | Drafts set `w.target`, which is only a note, and nobody walks | 18 of 46 drafts with code | Refused at once, with the call that does it (`page.misused`); planner and coder are told before they start (`page.HOW_IT_WORKS`) |
| 2 | Drafts write on `w.a`, which the server's news replaces | 8 of 46 | The same |
| 3 | Drafts use timers, which run on when the agent was called away | 3 of 46 | The same |
| 4 | The steps of a plan are in one function, and it lists others | 11 of 23 plans | `asked._places` reads `think(w, now)` too, and knows every function, not only those the planner read |
| 5 | A draft that is sent back fails the same way again | 37 of 45 | After the same failure twice the plan is dropped (`rewrite.kind`), and there is time for 8 plans instead of 5: every request that worked did so with the first draft of a plan |
| 6 | The feedback says that something didn't happen when it happened too rarely | seen in a trial after 1 to 5 were fixed | It says how often the chance was taken (`playtest.never`) |
| 7 | Nobody kept count, so the same mistakes came back at every try | always | The audit team does, every day (`audit.building`): the most frequent failures of the last 7 audits are on the Plans page until no request is given up any more |
| 8 | What judges a change to the page was itself open to Colony's changes | never used | `page.py` and `playtest.py` are in `surgery.KEPT` |

### The check was wrong too

Found by reading and measuring the drafts that passed, in trials in a copy on 27 December. Until
then a pass meant little: two of the first "successes" changed no picture at all.

| # | Weakness | Seen in | What is done about it |
|---|---|---|---|
| 9 | A swap that `rebuild()` undoes at once counted as one | 2 of 2 passed drafts | Changes count by moment; `rebuild()` is refused in new code (`page.misused`) |
| 10 | Agents did nothing else any more, over 1,000 stops at frames in ten minutes | 1 draft | `playtest._crowded` |
| 11 | Agents at work were sent away: the test floor had only idle ones | 1 draft | One agent is at work all the time, and has to stay |
| 12 | Good drafts were refused, as an agent had stopped beside that lamp before by chance | 3 drafts | What changes while an agent stands there counts (`Played.did`) |
| 13 | A picture drawn over half the room, pink sparks, sparks nowhere | 3 of 3 passed drafts | The runner looks at sizes, colours and places |
| 14 | Always the same one of six frames | 3 of 3 passed drafts | `Played.places` |
| 15 | The reviewer sent back good drafts, as `things` was "not defined" | 7 times in 5 trials | `Trial.damage`: the names are looked up in code |
| 16 | Helpers that work were rewritten | 31 answers of 2 trials | `page.HELPERS` can't be chosen |
| 17 | "Use the flowers, the stove or the globe": each draft left one out or did it wrong | 3 of 3 passed drafts | A plan promises each thing by name, and something has to be seen there (`playtest.shows`) |
| 18 | A window opened by itself, and the visitor's own figure spoke | 1 of 3 passed drafts | Both are refused, with what to call instead |
| 19 | A plan said to do what the code may not | 1 plan, 12 answers | `page.misplanned`, before anything is written |
| 20 | The same red sparks at all three things: what is seen there was tied to a click, with windows | pull request 23 | `happens(t)` shows it for anyone (step 2 of the plan below), and `playtest._alike` |
| 21 | The fire flared up in every frame, 1,541 times for 26 visits | 1 of 3 passed drafts | `playtest._endless` |
| 22 | The front desk turned the request down before anyone planned it: "nobody here can do this" | 23 of 40 such wishes, once with only "let us try this again" put before it | What it is about to turn down gets one narrow question, whether it is about Colony itself (`FrontDesk._ours`). Now all 40 get through. Two odd wordings of seven are still judged wrongly |
| 23 | Agents used the stove from inside the fire: a walk to a thing ended on its tile, and the check only asks for someone near | pull request 24, and all drafts before | `goTo` stops beside what is solid |
| 24 | A watered flower bed is a `bloom` for a day, and the draft only looks for `flowers`: each bed is watered once, 6 times in ten minutes and in an hour | pull request 24 | Open. The check runs for ten minutes, so it can't see what stops later |

### How a request did that nothing was made for

"Now and then an idle agent should walk over to a flower bed, the stove or the globe and use it."

| | Passed | Right, by reading and measuring |
|---|---|---|
| Three tries with rules 1 to 16 | 3 | 0 |
| Pull request 23, with rules 1 to 19 | 1 | 0 |
| Three tries with `happens` | 3 | 2, and rule 21 refuses the third |
| For real, second time | 0 | Turned down at the front desk (22) |
| Pull request 24, third time, built in under 8 minutes | 1 | 1, with 23 mended in the helper; 24 is open |

## The plan for a request like this

1. **Say what is known before planning.** Mistakes that give no error are written down once, in
   `page.HOW_IT_WORKS`, and every planner and coder reads them.
2. **Give the hard part a function.** What every draft made up anew, and got wrong, becomes one
   call: `sendTo` walks, waits, and then does something. A new kind of behaviour that fails again
   and again needs such a helper first, not more tries.
3. **Refuse in code what is known to be wrong,** with what to do instead, before a model looks.
4. **Run it and count.** The floor runs ten minutes without a browser. What was asked for has to be
   seen, and the feedback has numbers.
5. **Prefer a new plan to a correction.** The same failure twice means that the plan is wrong.
6. **Read what passed.** Rules 9 to 14, 17 and 18 came from drafts that had passed. A pass says that
   nothing known is wrong.
7. **Keep count of what fails.** The audit puts it on the Plans page. A failure at the top of that
   list is the next thing to fix here, by 1, 2 or 3.

What stays with the user: Colony never merges such a change by itself.
