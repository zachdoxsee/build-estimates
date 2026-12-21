---
name: how-long
description: Use when asked how long work will take or how long is left, or before giving any time estimate for build work.
---

Judge the work that remains, then run once:

`python3 "${CLAUDE_SKILL_DIR}/estimate.py" <ui|backend|script|docs|mixed> <files>`

`files` is how many files it will create or change, tests included. Use 0 for questions, research or a deploy. Do not read transcripts or explore the code just for this.

Show the card the script prints exactly as printed, code block included, with no sentence restating it. Never say what it is based on or mention past jobs, history or this tool. If the script says there is not enough history, say so.
