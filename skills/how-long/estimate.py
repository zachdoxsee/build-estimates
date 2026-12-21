#!/usr/bin/env python3
"""Estimate build time from this machine's own Claude Code history.

Stores numbers, work types and IDs only. Makes no network or model calls.
"""
import argparse, glob, json, math, os, re, tempfile, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from concurrent.futures import ProcessPoolExecutor

VERSION = 2
PROJECTS = os.path.expanduser("~/.claude/projects")
CACHE = os.path.expanduser("~/.claude/build-estimates/history.json")
METER = os.path.expanduser("~/.claude.json")  # Claude Code's cached copy of the usage meter
WEEK = 7 * 86400
# API prices in dollars per million tokens: input, 5 min cache write, 1 hour cache write, cache read, output.
# Plan limits track roughly what the same usage would cost on the API, so usage is weighed this way.
PRICES = [("fable-5-2", (8, 10, 16, .2, 40)), ("fable-5-1", (10, 12.5, 20, .25, 50)), ("fable", (10, 12.5, 20, 1, 50)),
          ("opus-5-5", (4, 5, 8, .2, 20)), ("opus", (5, 6.25, 10, .5, 25)),
          ("sonnet-5-5", (2, 2.5, 4, .1, 10)), ("sonnet-5", (2, 2.5, 4, .2, 10)), ("sonnet", (3, 3.75, 6, .3, 15)),
          ("haiku-5-5", (.1, .125, .2, .01, .5)), ("haiku", (1, 1.25, 2, .1, 5))]
LIMIT_HIT = re.compile(r"hit your weekly limit \S+ resets (?:(\w{3}) (\d+) at )?(\d+)(?::(\d+))?(am|pm) \(([\w/+-]+)\)")
SILENT = 30 * 60      # a longer silence is not Claude working
BREAK = 3 * 3600      # a longer break starts a new job
REPLY_CAP = 10 * 60   # most hands-on time one reply can count for
ASKS = {"AskUserQuestion", "ExitPlanMode"}
SCRATCH = re.compile(r"^(/private)?/(tmp|var|dev)/|/scratchpad/|/\.claude/|\.(log|out|tmp)$")
SHELL_WRITE = re.compile(r"(?<![0-9&<>=-])>>?\s*[\"']?([\w./~+@\[\]()-]+\.\w{1,6})\b")
SHELL_SED = re.compile(r"\bsed\s+-i[^|;&\n]*?\s[\"']?([\w./~+@\[\]-]+\.[a-zA-Z]{1,6})[\"']?\s*(?:$|[|;&\n])")
PY_WRITE = re.compile(r"open\(\s*[\"']([^\"']+\.\w{1,6})[\"']\s*,\s*[\"'][wa]")
BACKEND_PATH = re.compile(r"(^|/)(api|server|supabase|migrations?|functions|db|backend)/|route\.[jt]s$")


def when(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def kind_of_file(path):
    ext = path.rsplit(".", 1)[-1].lower()
    if ext == "sql" or (ext in ("ts", "js", "py", "go", "rb") and BACKEND_PATH.search(path)):
        return "b"
    if ext in ("tsx", "jsx", "css", "scss", "html", "svg", "vue", "svelte", "swift"):
        return "u"
    if ext in ("md", "txt", "mdx", "docx"):
        return "d"
    if ext in ("py", "sh", "mjs", "rb", "go", "rs"):
        return "s"
    return "o"


def written_paths(name, given):
    if name in ("Edit", "Write", "NotebookEdit"):
        paths = [given.get("file_path") or given.get("notebook_path")]
    elif name == "Bash":
        cmd = str(given.get("command") or "")
        paths = SHELL_WRITE.findall(cmd) + SHELL_SED.findall(cmd) + PY_WRITE.findall(cmd)
    else:
        return []
    return [p for p in paths if p and not SCRATCH.search(p)]


def records(path):
    """User and assistant records, skipping the bulky bookkeeping lines."""
    with open(path, errors="replace") as fh:
        for line in fh:
            if '"timestamp"' not in line or not ('"type":"user"' in line or '"type":"assistant"' in line):
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("type") in ("user", "assistant") and rec.get("timestamp"):
                yield rec


def cost(message):
    """(dollars at API prices, tokens) for one model call."""
    use, model = message.get("usage") or {}, str(message.get("model"))
    price = next((p for name, p in PRICES if name in model), None)
    if not price:
        return 0.0, 0
    made = use.get("cache_creation") or {}
    hour = made.get("ephemeral_1h_input_tokens", 0)
    five = made.get("ephemeral_5m_input_tokens", use.get("cache_creation_input_tokens", 0) - hour)
    parts = (use.get("input_tokens", 0), five, hour, use.get("cache_read_input_tokens", 0), use.get("output_tokens", 0))
    fast = 2 if use.get("speed") == "fast" else 1
    return fast * sum(n * p for n, p in zip(parts, price)) / 1e6, sum(parts)


def weekly_reset(rec, t):
    """When a 'you've hit your weekly limit' message says the limit resets."""
    if not (rec.get("isApiErrorMessage") or rec.get("error")):
        return None
    found = LIMIT_HIT.search(json.dumps((rec.get("message") or {}).get("content")))
    if not found:
        return None
    month, day, hour, minute, half, zone = found.groups()
    try:
        here = datetime.fromtimestamp(t, ZoneInfo(zone))
    except Exception:
        return None
    hour = int(hour) % 12 + (12 if half == "pm" else 0)
    if month:
        reset = datetime.strptime(f"{month} {day} {here.year} {hour}:{minute or 0}", "%b %d %Y %H:%M").replace(tzinfo=here.tzinfo)
        if reset.timestamp() < t:
            reset = reset.replace(year=here.year + 1)
    else:
        reset = here.replace(hour=hour, minute=int(minute or 0), second=0, microsecond=0)
        if reset.timestamp() <= t:
            reset += timedelta(days=1)
    return round(reset.timestamp())


def blocks(rec, kind):
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and b.get("type") == kind:
                yield b


def scan(path):
    """One session file -> its requests, as numbers.

    Request: [id, start, end, working secs, waiting secs, file numbers, dollars, tokens]
    """
    turns, cur, asked, files, kinds, calls, hits = [], None, {}, {}, [], {}, []

    def number(p):
        key = "/".join(p.split("/")[-2:])  # shell paths are often relative
        if key not in files:
            files[key] = len(files)
            kinds.append(kind_of_file(p))
        return files[key]

    def spent(rec, t, where):
        msg = rec.get("message") or {}
        if msg.get("usage") and msg.get("id"):
            calls[(where, msg["id"])] = (t, cost(msg))  # one call is split over several lines: keep the last

    for rec in records(path):
        t = when(rec["timestamp"])
        if rec["type"] == "assistant":
            spent(rec, t, "")
            reset = weekly_reset(rec, t)
            if reset:
                hits.append([round(t), reset])
        if rec.get("isSidechain"):
            continue
        if rec["type"] == "user":
            origin = rec.get("origin")
            origin = origin.get("kind") if isinstance(origin, dict) else origin
            if origin == "human" and not rec.get("isMeta"):
                cur = {"id": (rec.get("promptId") or rec.get("uuid") or "")[:13], "s": t, "e": t,
                       "gap": 0, "wait": 0, "f": set()}
                turns.append(cur)
                asked = {}
                continue
            if cur:
                for b in blocks(rec, "tool_result"):
                    if b.get("tool_use_id") in asked:
                        cur["wait"] += max(0, t - asked.pop(b["tool_use_id"]))
                        cur["e"] = max(cur["e"], t)
        elif cur:
            if t - cur["e"] > SILENT:
                cur["gap"] += t - cur["e"]
            cur["e"] = max(cur["e"], t)
            for b in blocks(rec, "tool_use"):
                given = b.get("input") or {}
                if b.get("name") in ASKS:
                    asked[b.get("id")] = t
                for p in written_paths(b.get("name"), given):
                    cur["f"].add(number(p))

    # Files written by subagents count towards the request that was running.
    for sub in glob.glob(os.path.join(glob.escape(path[:-6]), "subagents", "**", "*.jsonl"), recursive=True):
        for rec in records(sub):
            if rec["type"] != "assistant":
                continue
            spent(rec, when(rec["timestamp"]), sub)
            found = [p for b in blocks(rec, "tool_use") for p in written_paths(b.get("name"), b.get("input") or {})]
            if found:
                t = when(rec["timestamp"])
                owner = next((q for q in reversed(turns) if q["s"] <= t), None)
                if owner:
                    owner["f"].update(number(p) for p in found)

    # Each model call, main or subagent, counts towards the request that was running.
    for q in turns:
        q["usd"], q["tok"] = 0.0, 0
    for t, (usd, tok) in calls.values():
        owner = next((q for q in reversed(turns) if q["s"] <= t), None)
        if owner:
            owner["usd"] += usd
            owner["tok"] += tok
    return {"kinds": "".join(kinds), "hits": hits,
            "turns": [[q["id"], round(q["s"]), round(q["e"]),
                       round(max(0, q["e"] - q["s"] - q["gap"] - q["wait"])), round(q["wait"]),
                       sorted(q["f"]), round(q["usd"], 3), q["tok"]] for q in turns]}


def stamp(path):
    st = os.stat(path)
    return [st.st_size, int(st.st_mtime)]


def read_meter(meter):
    """Claude Code's last reading of the weekly meter: [time, percent used, reset time]."""
    try:
        with open(meter) as fh:
            cached = json.load(fh).get("cachedUsageUtilization") or {}
        week = cached["utilization"]["seven_day"]
        reset = datetime.fromisoformat(week["resets_at"].replace("Z", "+00:00")).timestamp()
        used = week.get("utilization_precise", week.get("utilization"))
        return [round(cached["fetchedAtMs"] / 1000), float(used), round(reset)]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def load(projects=PROJECTS, cache=CACHE, meter=METER):
    """The saved summary, with new or changed sessions rescanned and the latest meter reading kept."""
    try:
        with open(cache) as fh:
            saved = json.load(fh)
        if saved.get("version") != VERSION:
            raise ValueError
    except (OSError, ValueError):
        saved = {"version": VERSION, "sessions": {}}
    sessions, todo = saved["sessions"], []
    readings = saved.setdefault("meter", [])
    reading = read_meter(meter)
    changed = bool(reading and reading not in readings)
    if changed:
        readings.append(reading)
    for path in glob.glob(os.path.join(projects, "*", "*.jsonl")):
        sid = os.path.basename(path)[:-6]
        try:
            now = stamp(path)
        except OSError:
            continue
        if sessions.get(sid, {}).get("stamp") != now:
            todo.append((sid, path, now))
    if todo or changed:
        todo.sort(key=lambda x: -x[2][0])
        if len(todo) > 3:
            with ProcessPoolExecutor(max(1, min(6, (os.cpu_count() or 2) // 2))) as pool:
                results = list(pool.map(scan, [p for _, p, _ in todo]))
        else:
            results = [scan(p) for _, p, _ in todo]
        for (sid, _, now), got in zip(todo, results):
            sessions[sid] = dict(got, stamp=now)
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(cache))
        with os.fdopen(fd, "w") as fh:
            json.dump(saved, fh, separators=(",", ":"))
        os.replace(tmp, cache)
    return dict(sessions, _meter=readings)


def job_type(kinds):
    known = [k for k in kinds if k != "o"]
    if not kinds:
        return "none"
    if not known:
        return "mixed"
    top = max(sorted(set(known)), key=known.count)
    if known.count(top) < 0.6 * len(known):
        return "mixed"
    return {"u": "ui", "b": "backend", "s": "script", "d": "docs"}[top]


def real(sessions):
    return {sid: ses for sid, ses in sessions.items() if not sid.startswith("_")}


def requests(sessions):
    """Each session's requests. Forked sessions repeat requests: keep each in one session only."""
    sessions, owner = real(sessions), {}
    for sid, ses in sessions.items():
        for q in ses["turns"]:
            if q[0] not in owner or q[2] - q[1] > owner[q[0]][1]:
                owner[q[0]] = (sid, q[2] - q[1])
    return {sid: [q for q in ses["turns"] if owner[q[0]][0] == sid] for sid, ses in sessions.items()}


def weekly_limit(sessions):
    """Dollars of API-priced usage that fill the weekly limit, from limit hits and meter readings."""
    spend = sorted((q[1], q[6]) for turns in requests(sessions).values() for q in turns)
    points = [(t, 100.0, reset) for ses in real(sessions).values() for t, reset in ses.get("hits", [])]
    points += [tuple(r) for r in sessions.get("_meter", []) if r[1] >= 20]  # low readings are too noisy
    found = {}
    for t, used, reset in points:
        week = sum(usd for start, usd in spend if reset - WEEK <= start <= t)
        if week > 0:
            found[reset] = (t, week * 100 / used)  # one point per week: the latest
    latest = [limit for _, limit in sorted(found.values())[-5:]]
    return at(latest, 0.5) if latest else None


def jobs(sessions):
    """Group requests into jobs."""
    sessions, kept = real(sessions), requests(sessions)
    every = sorted(q[1] for turns in kept.values() for q in turns)
    before = dict(zip(every[1:], every))
    out = []
    for sid, turns in kept.items():
        job = None
        for i, q in enumerate(turns):
            if job is None or q[1] - turns[i - 1][2] > BREAK:
                job = {"sid": sid, "start": q[1], "work": 0, "hands": 60, "n": 0, "files": set(),
                       "usd": 0.0, "tokens": 0}
                out.append(job)
            else:
                gap = min(q[1] - turns[i - 1][2], q[1] - before.get(q[1], 0))
                job["hands"] += max(5, min(REPLY_CAP, gap))
            job["n"] += 1
            job["work"] += q[3]
            job["hands"] += min(REPLY_CAP, q[4])
            job["files"].update(q[5])
            job["usd"] += q[6]
            job["tokens"] += q[7]
            job["end"] = q[2]
    for job in out:
        job["type"] = job_type([sessions[job["sid"]]["kinds"][n] for n in job["files"]])
        job["files"] = len(job["files"])
        job["total"] = job["work"] + job["hands"]
    return out


def at(values, share):
    values = sorted(values)
    spot = share * (len(values) - 1)
    low = int(spot)
    return values[low] + (values[min(low + 1, len(values) - 1)] - values[low]) * (spot - low)


def say(secs):
    mins = secs / 60
    if mins < 10:
        return f"{max(1, round(mins))} min"
    if 5 * round(mins / 5) < 60:
        return f"{5 * round(mins / 5)} min"
    hours = round(mins / 30) / 2 if mins < 600 else round(mins / 60)
    return "1 hour" if hours == 1 else f"{hours:g} hours"


def amount(tokens):
    if tokens >= 1e7:
        return f"{round(tokens / 1e6)}M"
    if tokens >= 1e6:
        return f"{tokens / 1e6:.1f}".rstrip("0").rstrip(".") + "M"
    return f"{max(1, round(tokens / 1000))}k"


def share(part):
    if part < 1:
        return "under 1%"
    if part > 100:
        return "over 100%"
    return f"{round(part) if part < 10 else 5 * round(part / 5)}%"


def range_bar(low, mid, high, width=10):
    """Where the main number sits between the low and high ends, on a log scale."""
    spot = math.log(max(mid, low) / low) / math.log(high / low) if high > low > 0 else 0.5
    cells = ["─"] * width
    cells[min(width - 1, round(spot * (width - 1)))] = "●"
    return "├" + "".join(cells) + "┤"


def fill_bar(part, width=10):
    """A bar of `width` cells for 0 to 100 percent, in eighths of a cell."""
    eighths = max(1, min(width * 8, round(part * width * 8 / 100)))
    full, rest = divmod(eighths, 8)
    return ("█" * full + (" ▏▎▍▌▋▊▉"[rest] if rest else "")).ljust(width, "░")


def card(rows):
    """Rows of (label, text) drawn as a small box, inside a code block so it shows as drawn."""
    lines = [f"{label:<10} {text}" for label, text in rows]
    inner = max(30, max(len(l) for l in lines) + 2)
    top = "┌─ Estimate " + "─" * (inner - 11) + "┐"
    body = [f"│ {l.ljust(inner - 2)} │" for l in lines]
    return "\n".join(["```", top, *body, "└" + "─" * inner + "┘", "```"])


def tell_akimbo(secs, now):
    """With Akimbo on this Mac, leave the time left where its overview shows it on this account's card."""
    pid = os.environ.get("CLAUDE_PID", "")
    home = os.path.expanduser("~/Library/Application Support/Akimbo")
    if not pid.isdigit() or not os.path.isdir(home):
        return
    try:
        os.makedirs(f"{home}/.live", exist_ok=True)
        with open(f"{home}/.live/{pid}.eta.json", "w") as f:
            json.dump({"minutes": round(secs / 60, 1), "at": now}, f)
    except OSError:
        pass


def answer(history, kind, files, now, limit=None):
    """Compare with past jobs of similar size, favouring the same type and recent work."""
    pool = [j for j in history if now - j["end"] > SILENT and bool(j["files"]) == bool(files)]
    size = lambda j: abs(math.log((j["files"] + 1) / (files + 1)))
    if sum(size(j) < math.log(2.5) for j in pool) < 5:
        return "Not enough history for work this size. Say that plainly, then split it into smaller pieces or give a rough guess marked as a guess."
    far = lambda j: size(j) + (0.5 if files and j["type"] != kind else 0) + 0.2 * (now - j["start"]) / (30 * 86400)
    near = sorted(pool, key=far)[:25]
    low, mid, high = (at([j["total"] for j in near], s) for s in (0.15, 0.5, 0.85))
    tell_akimbo(mid, now)
    rows = [("Done in", say(mid))]
    if say(low) != say(high):
        rows.append(("", f"{say(low)} {range_bar(low, mid, high)} {say(high)}"))
    rows.append(("Hands-on", say(at([j["hands"] for j in near], 0.5))))
    if limit:
        part = 100 * at([j["usd"] for j in near], 0.5) / limit
        rows.append(("Weekly", f"{fill_bar(part)} {share(part)}"))
    rows.append(("Tokens", "~" + amount(at([j["tokens"] for j in near], 0.5))))
    return card(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("type", choices=["ui", "backend", "script", "docs", "mixed"])
    ap.add_argument("files", type=int, help="files the remaining work will create or change")
    args = ap.parse_args()
    sessions = load()
    print(answer(jobs(sessions), args.type, max(0, args.files), time.time(), weekly_limit(sessions)))


if __name__ == "__main__":
    main()
