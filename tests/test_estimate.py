import json, os, sys, tempfile, unittest
from datetime import datetime, timezone
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "how-long"))
import estimate as e

T0 = 1_780_000_000


def rec(kind, t, content, **more):
    at = datetime.fromtimestamp(T0 + t, timezone.utc).isoformat().replace("+00:00", "Z")
    return dict({"type": kind, "timestamp": at, "uuid": f"u{t}", "message": {"content": content}}, **more)


def ask(t, pid):
    return rec("user", t, "SECRET words", origin={"kind": "human"}, promptId=pid)


def tool(t, name, tid="x", **given):
    return rec("assistant", t, [{"type": "tool_use", "name": name, "id": tid, "input": given}])


def result(t, tid):
    return rec("user", t, [{"type": "tool_result", "tool_use_id": tid, "content": "ok"}])


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.projects = os.path.join(self.dir.name, "projects")
        self.cache = os.path.join(self.dir.name, "c", "history.json")

    def write(self, name, recs):
        path = os.path.join(self.projects, "p", name + ".jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.writelines(json.dumps(r, separators=(",", ":")) + "\n" for r in recs)
        return path

    def jobs(self):
        return e.jobs(self.load())

    def load(self, meter=None):
        return e.load(self.projects, self.cache, meter or os.path.join(self.dir.name, "no-meter.json"))


class Scan(Base):
    def test_work_waits_and_silence(self):
        self.write("a", [ask(0, "p1"), tool(60, "Edit", file_path="/r/A.tsx"),
                         tool(120, "AskUserQuestion", "q"), result(420, "q"),
                         tool(480, "Bash", command="echo hi > src/b.css"),
                         tool(480 + 7200, "Read", file_path="/r/c")])
        job, = self.jobs()
        self.assertEqual(job["work"], 180)          # 7680 less 300 waiting, less 7200 silent
        self.assertEqual(job["hands"], 60 + 300)
        self.assertEqual((job["files"], job["type"]), (2, "ui"))

    def test_long_break_starts_new_job_and_reply_is_capped(self):
        self.write("a", [ask(0, "p1"), tool(60, "Read"), ask(60 + 3600, "p2"), tool(3700, "Read"),
                         ask(3700 + 4 * 3600, "p3"), tool(3800 + 4 * 3600, "Read")])
        first, second = self.jobs()
        self.assertEqual((first["n"], first["hands"], second["n"]), (2, 60 + 600, 1))

    def test_forked_session_counted_once(self):
        self.write("a", [ask(0, "p1"), tool(60, "Read")])
        self.write("b", [ask(0, "p1"), tool(60, "Read"), ask(90, "p2"), tool(100, "Read")])
        self.assertEqual(sum(j["n"] for j in self.jobs()), 2)

    def test_subagent_files_count(self):
        path = self.write("a", [ask(0, "p1"), tool(60, "Agent")])
        sub = os.path.join(path[:-6], "subagents", "agent-1.jsonl")
        os.makedirs(os.path.dirname(sub))
        with open(sub, "w") as fh:
            fh.write(json.dumps(tool(30, "Write", file_path="/r/x.sql"), separators=(",", ":")) + "\n")
        job, = self.jobs()
        self.assertEqual((job["files"], job["type"]), (1, "backend"))

    def test_same_name_in_other_folders_counts_separately(self):
        self.write("a", [ask(0, "p1"), tool(60, "Write", file_path="/r/app/one/page.tsx"),
                         tool(70, "Write", file_path="/r/app/two/page.tsx"),
                         tool(80, "Bash", command="sed -i '' s/a/b/ app/two/page.tsx")])
        self.assertEqual(self.jobs()[0]["files"], 2)

    def test_scratch_files_ignored(self):
        self.assertEqual(e.written_paths("Bash", {"command": "ls > /tmp/x.txt 2>/dev/null"}), [])

    def test_only_changed_sessions_rescanned(self):
        self.write("a", [ask(0, "p1"), tool(60, "Read")])
        self.write("b", [ask(9, "p2"), tool(60, "Read")])
        self.jobs()
        real, seen = e.scan, []
        e.scan = lambda p: seen.append(os.path.basename(p)) or real(p)
        self.addCleanup(setattr, e, "scan", real)
        self.write("b", [ask(9, "p2"), tool(60, "Read"), ask(99, "p3"), tool(160, "Read")])
        self.jobs()
        self.assertEqual(seen, ["b.jsonl"])

    def test_summary_holds_no_text_or_names(self):
        self.write("a", [ask(0, "p1"), tool(60, "Edit", file_path="/r/hush.tsx")])
        self.jobs()
        with open(self.cache) as fh:
            saved = fh.read()
        for word in ("SECRET", "hush", "/r/"):
            self.assertNotIn(word, saved)


def past(n, files, total, kind="ui"):
    return [{"files": files, "type": kind, "total": total, "hands": total // 4, "start": T0, "end": T0,
             "usd": total / 360, "tokens": total * 1000} for _ in range(n)]


class Answer(unittest.TestCase):
    def test_answer_is_only_the_estimate(self):
        out = e.answer(past(9, 8, 3600), "ui", 8, T0 + 9999)
        self.assertEqual(out, "\n".join([
            "```",
            "┌─ Estimate ───────────────────┐",
            "│ Done in    1 hour            │",
            "│ Hands-on   15 min            │",
            "│ Tokens     ~3.6M             │",
            "└──────────────────────────────┘",
            "```"]))

    def test_range(self):
        out = e.answer(past(5, 8, 1800) + past(5, 8, 3600) + past(5, 8, 7200), "ui", 8, T0 + 9999)
        self.assertIn("│            30 min ├────●─────┤ 2 hours │", out)
        self.assertEqual(len({len(line) for line in out.splitlines()[1:-1]}), 1)   # box edges line up

    def test_thin_history(self):
        self.assertTrue(e.answer(past(4, 8, 3600), "ui", 8, T0 + 9999).startswith("Not enough history"))
        self.assertTrue(e.answer(past(50, 8, 3600), "ui", 500, T0 + 9999).startswith("Not enough history"))

    def test_job_still_running_is_left_out(self):
        self.assertTrue(e.answer(past(9, 8, 3600), "ui", 8, T0 + 60).startswith("Not enough history"))

    def test_no_files_means_question_or_deploy(self):
        out = e.answer(past(9, 0, 300, "none") + past(30, 1, 3600), "ui", 0, T0 + 9999)
        self.assertIn("Done in    5 min", out)

    def test_times_read_naturally(self):
        self.assertEqual([e.say(s) for s in (20, 240, 1380, 3500, 5400, 40000)],
                         ["1 min", "4 min", "25 min", "1 hour", "1.5 hours", "11 hours"])


if __name__ == "__main__":
    unittest.main()


def call(t, mid, model="claude-opus-5-5", **use):
    return rec("assistant", t, [{"type": "text", "text": "SECRET"}], message={"id": mid, "model": model, "usage": use, "content": []})


class Usage(Base):
    def test_calls_count_once_and_subagents_count(self):
        path = self.write("a", [ask(0, "p1"), call(10, "m1", input_tokens=1_000_000, output_tokens=10),
                                call(11, "m1", input_tokens=1_000_000, output_tokens=100_000)])
        sub = os.path.join(path[:-6], "subagents", "s.jsonl")
        os.makedirs(os.path.dirname(sub))
        with open(sub, "w") as fh:
            fh.write(json.dumps(call(20, "m2", model="claude-sonnet-5-5", cache_read_input_tokens=1_000_000), separators=(",", ":")) + "\n")
        job, = self.jobs()
        self.assertEqual(job["tokens"], 2_100_000)
        self.assertAlmostEqual(job["usd"], 4 + 2 + 0.1)   # opus input and output, sonnet cache read

    def test_weekly_limit_from_a_limit_hit(self):
        hit = rec("assistant", 5000, [{"type": "text", "text": "You've hit your weekly limit · resets 9pm (UTC)"}], error="rate_limit")
        self.write("a", [ask(0, "p1"), call(10, "m1", output_tokens=10_000_000), hit])
        self.assertAlmostEqual(e.weekly_limit(self.load()), 200)

    def test_weekly_limit_from_the_meter(self):
        self.write("a", [ask(0, "p1"), call(10, "m1", output_tokens=1_000_000)])
        meter = os.path.join(self.dir.name, "claude.json")
        reset = datetime.fromtimestamp(T0 + 86400, timezone.utc).isoformat()
        with open(meter, "w") as fh:
            json.dump({"cachedUsageUtilization": {"fetchedAtMs": (T0 + 100) * 1000, "utilization": {
                "seven_day": {"utilization_precise": 40.0, "resets_at": reset}}}}, fh)
        self.assertAlmostEqual(e.weekly_limit(self.load(meter)), 50)
        with open(self.cache) as fh:
            self.assertEqual(len(json.load(fh)["meter"]), 1)   # kept for later weeks

    def test_answer_shows_share_of_weekly_limit(self):
        out = e.answer(past(25, 8, 3600), "ui", 8, T0 + 9999, limit=1000)
        self.assertIn("Weekly     ▏░░░░░░░░░ 1%", out)
        out = e.answer(past(25, 8, 3600 * 50), "ui", 8, T0 + 99999, limit=1000)
        self.assertIn("Weekly     █████░░░░░ 50%", out)
        out = e.answer(past(25, 8, 3600 * 200), "ui", 8, T0 + 999999, limit=1000)
        self.assertIn("Weekly     ██████████ over 100%", out)
