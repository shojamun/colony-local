# Reading the web

```
colony read URL...                          the text of the pages
colony read URL... --ask "QUESTION"         facts that answer it, each with a quote
colony read URL... --fields title,price     a table of the items on the page
        --follow N   N linked pages on the same sites too
        --browser    open in a browser right away     --fresh   no copy from the last day
```

Typing an address allows that site for that run. In code, `web.Reader(allowed=...)` opens only
the sites it is given, for roles that may (`policy.py`).

## The researcher does it itself

```
colony research "QUESTION"                  it picks the pages; --json for all it found
colony sites [--allow SITE] [--remove SITE] the sites it may open
```

`research.investigate(desk, reader, question)` is the same for any team. Each turn (5 at most) the
researcher sees its facts so far and the links on the pages it read, and opens up to 3 more pages
or says it has enough. It stops at 8 pages. The answer is a list of points, each with its facts.

| It can't | Because |
|---|---|
| open a site you didn't approve, or approve one | the list is checked in code; only the command changes it |
| send anything along | an address it writes itself may not have a `?` |
| run scripts while it reads | they can see Colony's log and source, and what strangers wrote is on its desk |
| state a number its quotes don't have | code sets the point aside, and shows it as set aside |

| Question (2026-12-24) | Result |
|---|---|
| Eiffel Tower: height, finished, visitors | 5 points from 1 page, 33 s |
| Python 3.14: when, what is new | 10 points from 3 pages, 62 s |
| Crawlee: what, licence, Python version | 6 pages, 36 s. The first two right; for the version only "Python 3" (it is 3.10 or later) |
| Weather next Tuesday | nothing found, 5 s, no guess |

There is no search, so it depends on guessing a first address on an approved site. 

**The architecture review asks it too.** Before it drafts a design (at most 4 a day) it may ask one
general question. One that names Colony or its files is not asked, since words of it end up in the
addresses that are opened. The design's pages are listed under it on the Plans tab.

Tried on 4 real problems (2026-12-24): 30 to 64 s each; 3 gave notes, 1 gave none. Side by side, the
designs with notes were not clearly better than those without. Look again after a week of reviews.

## How it works

| Step | What does it |
|---|---|
| Queue, retries, robots.txt, waiting | Crawlee |
| Fetch the page | Crawlee's plain client; most pages need no more |
| Open it in a browser | Edge through Playwright, only if the page has scripts and under 400 characters of text. Scrolls up to 5 times |
| Page to text | Trafilatura; all the page's text where it keeps under a quarter (lists of products) |
| Text to facts or rows | gemma4:12b, with no tools |
| Check | code: a quote must be on the page word for word, the values of a row close together |
| Copy | `var/web/<site>/`, dated; reused for a day |

## What it won't do

- Pass for a person. It says it is `colony-research`. Crawlee's default is to pose as a browser.
- Go where robots.txt says no, or where robots.txt can't be read. It waits a second between two
  pages of a site, or longer if the site asks.
- Try again in a browser when a site refuses it. No sign-ins, forms or CAPTCHAs.
- Let a page reach this PC. An open page could otherwise call Colony and the models (tried: it
  could). The browser's only way out is `web.gate()`, which looks every name up itself and lets
  through https to public addresses.

## Measured (2026-12-23)

| Page | Result |
|---|---|
| Sample shop, `--fields title,price` | 20 of 20 rows, 9 s |
| The same kind of list written by a script | 10 of 10 rows, 10 s |
| 3 articles, one question | 8 facts, all with a real quote, 17 s |

One of those 3 articles gave nothing: the model took a page on half of the question for one that
doesn't answer it. The question now says "any part of it", and that page gives 1 or 2 facts.

**Limits.** A real quote proves where a fact comes from, not that it is true. It doesn't find
everything a page says. Finding pages (search) is not built: it needs an account.

## Why Crawlee's own "browser if needed" crawler isn't used

`AdaptivePlaywrightCrawler` needs scikit-learn, two HTML parsers and more, to learn what the
400-character rule decides at once.
