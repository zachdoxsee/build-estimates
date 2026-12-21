# build-estimates

A Claude Code plugin that gives realistic time estimates for build work. The numbers come from your own Claude Code history on your machine, not from how long a human team would take.

Claude tends to say a build will take "about a week" when it actually takes a few hours with Claude and subagents doing the work. This tool fixes that by measuring how long similar jobs really took you.

## What you get

Ask Claude "how long will this take?" or "how long is left?". Claude also checks before it gives any time estimate on its own. You get a small card back:

```
┌─ Estimate ───────────────────────────┐
│ Done in    20 min                    │
│            6 min ├──────●───┤ 45 min │
│ Hands-on   8 min                     │
│ Weekly     ▏░░░░░░░░░ under 1%       │
│ Tokens     ~14M                      │
└──────────────────────────────────────┘
```

- **Time until done:** Claude working plus your replies, assuming you stay on it.
- **Hands-on time:** how much of that needs you.
- **Weekly and Tokens:** the share of your weekly plan limit the work should use, and its token total.
- **The range** is where the real time landed for about two thirds of past jobs. The dot shows where the main number sits in it.
- **With too little history** for work of that size, it says so instead of guessing.

It never says what the estimate is based on and never names past jobs.

## Install

On the machine where you use Claude Code:

```bash
claude plugin marketplace add zachdoxsee/build-estimates
```

```bash
claude plugin install build-estimates@zach-tools --scope user
```

Restart any open sessions. Each person gets estimates from their own history, so it only becomes useful once that machine has some Claude Code work on it.

To turn it off:

```bash
claude plugin disable build-estimates@zach-tools
```

## How it works

```
skills/how-long/SKILL.md     what Claude reads when the skill fires (a few lines)
skills/how-long/estimate.py  scans history and does the math
tests/test_estimate.py       tests on made-up transcripts
docs/design.md               design notes
```

1. Claude decides how much work remains: its type (`ui`, `backend`, `script`, `docs`, `mixed`) and how many files it will create or change.
2. It runs `estimate.py <type> <files>`.
3. The script reads Claude Code's session transcripts in `~/.claude/projects`, including subagent transcripts, and turns them into jobs:
   - A **request** starts when you send a message and ends at Claude's last activity before your next one.
   - Time waiting on your answers, and silent gaps over 30 minutes, are not counted as Claude working.
   - **Hands-on time** is the gap before each of your messages, capped at 10 minutes. Time spent in another session is never counted twice.
   - A break of over 3 hours starts a new **job**.
   - A job's **size** is the number of files written, by edits, shell commands or subagents. Scratch files in `/tmp` don't count.
   - A job's **type** is the kind of file most of its edits touched.
   - Forked sessions repeat earlier requests, and each one is counted once.
4. It takes the 25 past jobs closest in size, favoring the same type and recent work. It reports the median, the 15th to 85th percentile as the range, and the median hands-on time.
5. A job still running is left out.

### Usage

- Every model call in a job, including subagents, adds its tokens. Tokens are also priced at API rates for that model, since plan limits track roughly what the same work would cost on the API.
- The size of your weekly limit comes from two places on your machine: the times you hit it ("You've hit your weekly limit · resets ..."), and Claude Code's cached copy of the usage meter in `~/.claude.json`. For each, it adds up what that week had used so far and scales to 100%. It keeps the median of the last 5 weeks.
- The usage line gives the median job's share of that limit and its token total. Most of the tokens are context reread from cache, which counts for little against the limit.
- The 5-hour limit is not shown. It did not line up with local usage well enough to estimate.
- Before you have ever hit the weekly limit or Claude Code has cached a meter reading of 20% or more, the line gives tokens only.

The first run scans everything, which takes a few seconds even on many gigabytes of transcripts. After that, only new or changed sessions are rescanned, and an estimate takes about a quarter of a second.

## Privacy

- Everything runs locally. The script makes no network or model calls.
- The saved summary (`~/.claude/build-estimates/history.json`) holds only numbers, work types and IDs, plus the usage meter readings it has seen. It holds no message text, file names or project names. A test checks this.
- Claude never reads the transcripts itself. It only sees the one-line answer.

## Cost

- **Every session:** about 46 tokens for the skill's description (from `claude plugin details`).
- **Each estimate:** about 550 tokens added to the conversation and about 340 written, measured on live runs. It also takes two extra Claude calls, which reread the conversation so far, mostly from cache.

## Accuracy

Tested by replaying a few hundred real past jobs in date order, each estimated only from the jobs before it. About two thirds of real times landed inside the range, and the main number was typically off by under 2x. A bad size guess from Claude makes it somewhat worse. Hands-on time was typically off by about 10 minutes. Usage held up about as well as time. Giving the same answer for every job would be off by nearly 3x.

What the replay showed along the way:
- Size in files predicts time far better than anything else.
- Favoring the same work type and recent jobs helps a little. Recent jobs run faster than older ones.
- For "how long is left", sizing only the remaining work beat using the time already spent, so time spent isn't used.

## Limits

- **Very big builds probably run low.** Work spread over several days counts as separate jobs, so a whole product from scratch could take longer than estimated.
- **Accuracy depends on Claude's size guess.** The replay above shows how much a bad guess costs.
- **New machines have little history,** so expect "not enough history" at first.
- **Usage outside Claude Code on this machine** (claude.ai chat, Cowork, other computers) counts against the same limit but isn't seen. That makes the limit look smaller, so the percent leans high, which is the safe side.
- **Plan or limit changes** take a few weeks of new readings to show up.

## Development

```bash
python3 -m unittest discover -s tests
```

It needs Python 3.9 or later, with no packages to install.

## How this was built

1. Confirmed that Claude Code's transcripts have timestamps on every message and tool call, plus a marker for messages the person typed.
2. Settled the design: report both time until done and hands-on time. Run only when asked or before an estimate. Keep it tiny, with nothing running on every message and no model calls in the scan. Share it as a plugin, with each person using their own history.
3. Wrote the scanner test-first against made-up transcripts.
4. Picked the matching rules by replaying real history in date order and comparing settings.
5. Ran live Claude sessions to confirm the skill fires by itself and to measure token cost.
6. Added usage. Tried raw tokens, tokens without cache reads, and API-priced tokens against past limit hits. API price lined up best.
7. Switched the answer from a sentence to a drawn card. The script draws it, so Claude only copies it.
