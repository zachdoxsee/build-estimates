# Build estimates: design

Why: Claude guesses build times as if a human team were doing the work. This gives a real number from the person's own Claude history.

What it answers: how long until it is done (Claude working plus your replies, if you stay on it), how much of that is your hands-on time, and how much of your weekly plan limit and how many tokens it should use.

Rules
- The answer is only the estimate. Never "based on", never past job names or counts.
- With fewer than 5 similar jobs, say there is not enough history.
- Runs when someone asks how long, or when Claude is about to give a time estimate. Nothing runs on every message.
- Tiny: one description line in each session, a few lines of instructions, one script, one small card of output. No model calls in the scan.
- The saved summary holds numbers, work types, IDs and usage meter readings only. No text, file names or project names. It stays on the machine.
- Each person gets estimates from their own history.

Approaches considered
- Script over existing history (picked): real data from day one, stays current.
- Fixed table of averages in the skill: smaller, but goes stale.
- Logging each job as it happens: more exact, but always running and starts empty.

How it measures
- A request starts when the person sends a message and ends at Claude's last activity before the next one.
- Silent gaps over 30 minutes and time waiting on answers are not Claude working.
- Hands-on is the gap before each message, capped at 10 minutes, never counting time spent in another session twice.
- A break of over 3 hours starts a new job.
- Size is the number of files written, including by shell commands and subagents.
- The estimate compares the 25 closest past jobs by size, favouring the same work type and recent work. The range is the 15th to 85th percentile.
- Time left is the same estimate run on the remaining work only. On real history that beat using time already spent.

Usage
- Each request gets the tokens of every model call made while it ran, subagents included, and the same tokens priced at API rates.
- Weekly limit in dollars = what the week had used when a limit hit or a meter reading of 20% or more happened, scaled to 100%. Median of the last 5 weeks.
- Weighing options tried against past limit hits: raw tokens, tokens without cache reads, and API price. API price lined up far better and was picked.
- The 5-hour limit is left out: local usage at past 5-hour hits varied several times over, so it can't be estimated from one machine.
- Usage outside Claude Code on this machine is unseen, so the percent leans high.
