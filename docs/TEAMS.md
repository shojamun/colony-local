# Asking for anything

One place takes any request in plain words: the **Chat** tab of the dashboard, or

```powershell
uv run colony ask "Convert miles to km, and draw a 16x16 milestone icon"
```

The front desk (`frontdesk.py`) plans it, the teams (`teams.py`) do it, and someone who did
none of it checks the result against the request. Files land in `var/requests/<id>/`. What
nobody here can do is said, never quietly left out. `colony up` keeps the desk open.

| Team | Can | Can't |
|---|---|---|
| research | answer from public pages, with quotes and sources | search the web, sites you haven't approved |
| writing | letters, plans, ideas, everyday questions | look anything up, send or publish |
| experts | questions in math, science, health, law and logic, with the reasons | look anything up, replace a doctor or lawyer |
| art | pixel art up to 64x64, alone or as a set | photos, animation, words in pictures |
| code | one tested Python module of functions | files, web, windows, whole programs |

**The experts** (`experts.py`) are two at a time who don't see each other's work: one reasons, one
also has the code tool. If they agree, that is the answer. If not, a third sees both workings and
decides, and the answer says that they disagreed. On 52 hard questions, one try each, 2026-12-25:

| | Right | Wrong, and nothing warns of it |
|---|---|---|
| the writing team, who had these questions before | 44 | up to 8 |
| told to think step by step | 46 | up to 6 |
| the experts, about 17 s a question, two runs | 47 and 49 | 2 and 1 |

When two agreed, 82 of 85 answers were right. gemma4:12b with thinking on got 36, in 887 s.

A new team is one entry in `teams.everyone`: what it can do, in a sentence, and a function.
A request handled by one team reaches it word for word: rewording lost a size.

## Chats

The **Chat** tab holds any number of conversations (`chats.py`, `live.py`, `static/chat.js`).

| | How |
|---|---|
| Several at once | Two requests at a time, from different chats. Messages of one chat go in order, and can be sent before the last is answered |
| Live | Steps, and the text while it is written. The desk saves a snapshot to the store about 3 times a second, and the page's stream sends what changed. A page that connects again gets everything again |
| Stop | Ends a request within a second, in the middle of a sentence too. Finished steps stay |
| History | Every message stays in `colony.db`: search, rename, pin, archive, download. Nothing is deleted |
| Memory | The teams get the last answers and a summary of what was before. The planner says whether a message needs them at all; if not, they are left out |
| Restarts | The plan and every finished step are kept. After a crash another start goes on with the next step, about a minute later |
| Small talk | The front desk answers it itself, without a team or a check. Plain thanks and greetings don't even need a plan |

From the command line: `colony ask --after last "Now make it blue"`. The teams work from what was
said, not from the file, so a picture is drawn again rather than recoloured.

**What is cached, and what it saves** (2026-12-26):

| | Without | With |
|---|---|---|
| The model, loaded as soon as someone starts to write | about 25 s before a first answer | 1 s |
| The same question within a day, as the first message of a chat | the whole work again | at once. "Do it again" does it afresh |
| The model's own memory of the start of a prompt | 1.4 s for 4000 tokens | 0.3 s. Ollama does this; our prompts are mostly 600 tokens, so they aren't rearranged for it |

**People first.** While a request is worked on, Colony's own work waits before its next model call,
and it starts nothing new while someone is at the chat. One card holds one large model.

**What went wrong first**: with the earlier messages simply put before the new one, "a fun fact about
crabs" got the knots of five messages ago written again, and the final check asked for old requests.
Now the history says where it ends and that it is finished.

## Helpers for a large job

Eight icons used to come back as four: a plan had room for four parts, and nobody said the rest
was missing. Now a team brings in helpers when its part is a large one (`crew.py`):

1. The team's lead (the art director, or a squad lead for research and writing) says how many
   pieces it is, what each helper has to know, and what they must have in common. One thing, or
   pieces that need each other, stay with one.
2. Each piece gets a helper, up to 12, two at work at a time. They see only their own piece.
3. What a helper can't do goes to a fresh one, once, with the reason.
4. The lead looks at the finished set side by side and may have up to two pieces redone.
5. Helpers report to the lead, and the lead alone to the front desk, which has the whole checked
   against the request. What isn't there is named.

Finished pieces are kept, so a restart does only the rest. The chat shows how many are done. A
team grows if its entry in `teams.everyone` has a `Crew`. Code has none: it makes one module, on a
model too large to share the card.

**Why two at a time** (RTX 4070 Super, the same 8 calls, 2026-12-25):

| Calls at once | gemma4:12b | qwen3:14b, the code team's |
|---|---|---|
| 1 | 33 s | |
| 2 | 22 s | 28 s, 1 of 8 calls crashed |
| 3 | 24 s | |
| 4 | 16 s | 47 s, 4 of 8 crashed: it no longer fits on the card |

The server gives every model the same number of places, so four would speed up art and break code.

**The review works, on what was tried**: a good set of 8 passed 3 times of 3, and a snake planted
among farm icons was named 6 times of 6.

**What it still gets wrong**: a lead sometimes splits one message or a two-fact question, which
costs time or gives several versions, and now and then leaves a large job to one helper. The
`split` evals count both.

## How code gets tests it can be held to

The executor may not write its own tests, and nobody hands any in with a plain request. So the
test writer (`testwriter.py`) writes them from the spec, before there is code. It fills in cases
(a call, and what it gives); code turns them into pytest.

Code also checks each case first: that the result has the type the function returns, and that an
error it expects is one the spec names (every model here reads "the input never contains digits" as
"raises ValueError").

One wrong test makes correct code fail, or bends it, and about 1 in 8 is wrong. So the job goes:

1. qwen3:14b writes a version, without seeing the tests. gemma4:12b wrote those, so a pass means
   that two models agree. Done.
2. If it fails, gemma4:12b writes one too, hearing nothing of the first. If that passes, done, but
   the answer says that one model wrote both.
3. A test that versions by both models fail with the same result is wrong: it is dropped, and
   listed in the answer under "Check these yourself". If a version passes the rest, done.
4. Otherwise qwen3:14b repairs it with feedback, hints and retries. What it still gives against
   its feedback counts as evidence for step 3 as well. If no version is left standing, the
   answer is "Not built".

Code and tests can still share a wrong reading of the spec, and nobody here notices that.

**Loading the model that is already there first was tried, and undone** (2026-12-25). It saves up
to 80 s of swapping models, and looked safe on first tries. In a full run 3 of the first 8 cases
(durations, ranking, wrapping) then delivered wrong code as tested, against none before: Gemma
passes what it misread itself.

### Measured 2026-12-25, on 10 specs with known answers

Writing tests ("bugs" are 151 small faults put into the known-good code; some change nothing, so
can't be caught):

| | Right cases | Wrong cases | Bugs caught |
|---|---|---|---|
| gemma4:12b | 122 | 17 | 124 |
| qwen3:8b, whose form was read more strictly | 75 | 18 | 52 |

The whole code team, compared with the known answers on 15 to 27 calls each:

| Spec | Delivered | Calls that differ | Tests dropped | Seconds |
|---|---|---|---|---|
| roman | yes | 0 of 15 | 0 | 42 |
| intervals | yes | 1 of 26, on input that is no interval | 1 | 100 |
| rle | yes | 0 of 27 | 2 | 71 |
| wordfreq | yes | 0 of 27 | 0 | 40 |
| shipping | **no** | | 2 | 209 |
| duration | yes | 0 of 21 | 0 | 43 |
| ranking | **no** | | 0 | 210 |
| wrap | yes | **2 of 28**: words longer than the line | 2 | 426 |
| schedule | yes | 0 of 29 | 2 | 76 |
| calc | yes | 0 of 14 | 3 | 235 |

One run each, so another run can turn out differently; and the design was adjusted on these same
specs, so expect somewhat worse on new ones. In `wrap` the code never puts a
word after the last piece of a cut one, though the spec allows it. No test was left that catches
this: the two that touched it had wrong results themselves. The answer lists those two to check,
but doesn't say what is really wrong.

### Tried, and worse

- **A second reader before the code exists**, dropping cases it disagrees on: 17 wrong cases became
  2, but the ones dropped tested the hard rules. A shipping module with the wrong express price
  was then delivered as tested.
- **A model as judge of a failed test**: it backed a wrong one that three versions of the code had
  right. Models do sums and merges badly in their head; running code doesn't.
- **gemma4:12b with thinking on**: no answer within 9000 tokens on 4 of 5 specs, 70 s or more each.
- **Tests and first version by one model**: on two specs Gemma's code had the misreading its tests
  had, and correct modules by qwen3:14b were turned down.
- **Retries by the same model**: Gemma repeated the same failure 7 times out of 7, also with its
  own code shown to it. qwen3:14b solved that spec at its first try.
