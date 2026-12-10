import json
import random
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import experiments
import formats
import maintainer
import selfgrade
import selfimprove
import signals
import usage

NOW = int(time.time())
DAY = 86400


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE items (id INTEGER PRIMARY KEY, url TEXT, title TEXT, source TEXT DEFAULT 'S', kind TEXT DEFAULT 'news', published INTEGER, summary TEXT DEFAULT '',
        snippet TEXT DEFAULT '', importance INTEGER DEFAULT 3, level INTEGER DEFAULT 2, tags TEXT DEFAULT '[]', enriched INTEGER DEFAULT 2, group_id INTEGER, status TEXT DEFAULT '',
        saved INTEGER DEFAULT 0, read INTEGER DEFAULT 0);
    CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE courses (id INTEGER PRIMARY KEY, topic TEXT, ts INTEGER, intro TEXT DEFAULT '', steps TEXT);
    CREATE TABLE follows (term TEXT PRIMARY KEY, added INTEGER);
    CREATE TABLE eci (model TEXT PRIMARY KEY, eci REAL, lo REAL, hi REAL, released TEXT, org TEXT, access TEXT);
    CREATE VIRTUAL TABLE items_fts USING fts5(title, summary, snippet, tags, content='items', content_rowid='id');
    """)
    return con


def add(con, i, title="T", source="S", age=0.0, **kw):
    con.execute("INSERT INTO items(id,url,title,source,kind,published,summary,importance,group_id) VALUES(?,?,?,?,?,?,?,?,?)",
                (i, f"https://x/{i}", title, source, kw.get("kind", "news"), NOW - int(age * DAY), kw.get("summary", ""), kw.get("imp", 3), kw.get("group")))
    con.execute("INSERT INTO items_fts(rowid,title,summary,snippet,tags) VALUES(?,?,?,'')", (i, title, kw.get("summary", "")) + ("",)) if False else \
        con.execute("INSERT INTO items_fts(rowid,title,summary,snippet,tags) VALUES(?,?,?,?,'')", (i, title, kw.get("summary", ""), ""))


class Usage(unittest.TestCase):
    def setUp(self):
        usage._buf.clear()
        usage._last[0] = time.time()   # no flush from hit()

    def test_counts_times_and_skips_background_paths(self):
        usage.hit("/api/coach", 100, now=NOW)
        usage.hit("/api/coach", 300, error=True, now=NOW)
        usage.hit("/api/pulse", 5, now=NOW)
        usage.hit("/static/x.js", 5, now=NOW)
        self.assertEqual(len(usage._buf), 1)
        con = mem()
        self.assertEqual(usage.flush(con), 1)
        r = con.execute("SELECT n, errs, ms_sum, ms_max FROM uselog").fetchone()
        self.assertEqual(tuple(r), (2, 1, 400, 300))
        usage.hit("/api/coach", 50, now=NOW)
        usage.flush(con)
        self.assertEqual(tuple(con.execute("SELECT n, ms_sum FROM uselog").fetchone()), (3, 450))      # merges into the same day/path row

    def test_features_group_paths_and_flag_trend_and_unused(self):
        con = mem()
        con.executescript(usage.SCHEMA)
        day = lambda back: time.strftime("%Y-%m-%d", time.localtime(NOW - back * DAY))
        for back, path, n in ((1, "/api/coach", 6), (10, "/api/coach", 2), (2, "/api/session", 3), (3, "/api/session/done", 1), (2, "/api/zzz", 9)):
            con.execute("INSERT INTO uselog(day,path,n) VALUES(?,?,?)", (day(back), path, n))
        f = usage.features(con, NOW)
        by = {x["feature"]: x for x in f["used"]}
        self.assertEqual((by["Coach"]["week"], by["Coach"]["trend"]), (6, "up"))
        self.assertEqual(by["Today's session"]["month"], 4)                 # /api/session and /api/session/done are one feature
        self.assertNotIn("", by)                                            # unknown paths are not features
        self.assertIn("Verify this", f["unused"])

    def test_slow_needs_volume_and_a_slow_average(self):
        con = mem()
        con.executescript(usage.SCHEMA)
        d = time.strftime("%Y-%m-%d", time.localtime(NOW))
        con.executemany("INSERT INTO uselog(day,path,n,ms_sum,ms_max) VALUES(?,?,?,?,?)", [(d, "/api/slow", 10, 30000, 9000), (d, "/api/fast", 10, 500, 90), (d, "/api/rare", 2, 20000, 10000)])
        self.assertEqual([x["path"] for x in usage.slow(con, NOW)], ["/api/slow"])


class SelfGrade(unittest.TestCase):
    def test_spearman(self):
        self.assertEqual(selfgrade.spearman([1, 2, 3, 4], [1, 2, 3, 4]), 1.0)
        self.assertEqual(selfgrade.spearman([1, 2, 3, 4], [4, 3, 2, 1]), -1.0)
        self.assertIsNone(selfgrade.spearman([1, 1, 1], [1, 2, 3]))
        self.assertIsNone(selfgrade.spearman([1, 2], [1, 2]))

    def test_snapshot_window_and_grade(self):
        con = mem()
        selfgrade.ensure(con)
        n = 0
        for imp, outlets in ((1, 1), (2, 1), (3, 2), (4, 6), (5, 8)):
            for k in range(6):
                n += 1
                add(con, n, f"story {n}", "Src", age=2.0, imp=imp)
                for j in range(1, outlets):                                   # duplicates from other outlets, grouped under the head
                    add(con, 1000 + n * 10 + j, "dup", f"Out{j}", age=2.0, group=n)
        add(con, 5000, "too young", "S", age=0.5)                             # 12 h old: not recorded yet
        self.assertEqual(selfgrade.snapshot_coverage(con, NOW), 30)
        self.assertEqual(selfgrade.snapshot_coverage(con, NOW), 0)            # once only
        g = selfgrade.grade(con, NOW)
        self.assertTrue(g["ready"])
        self.assertGreater(g["rho"], 0.8)
        self.assertEqual([b["avg_outlets"] for b in g["by_score"]], [1.0, 1.0, 2.0, 6.0, 8.0])
        self.assertEqual((g["big"], g["big_recall"]), (12, 100))
        self.assertEqual(g["under"], [])
        trend = selfgrade.snapshot(con, NOW)
        self.assertEqual(len(trend), 1)
        self.assertEqual(len(selfgrade.snapshot(con, NOW)), 1)                # one point per week

    def test_under_and_over_scored_lists_and_labs_excluded(self):
        con = mem()
        selfgrade.ensure(con)
        for i in range(1, 25):
            add(con, i, f"filler {i}", "S", age=2.0, imp=3)
        add(con, 100, "Huge story rated 1", "Src", age=2.0, imp=1)
        for j in range(1, 7):
            add(con, 200 + j, "dup", f"Out{j}", age=2.0, group=100)
        add(con, 101, "Lonely hype rated 5", "Blog", age=2.0, imp=5)
        add(con, 102, "Lab post rated 5", "Lab", age=2.0, imp=5, kind="lab")
        selfgrade.snapshot_coverage(con, NOW)
        g = selfgrade.grade(con, NOW)
        self.assertEqual([x["title"] for x in g["under"]], ["Huge story rated 1"])
        self.assertEqual([x["title"] for x in g["over"]], ["Lonely hype rated 5"])      # the lab's own post is not an over-rating

    def test_not_ready_with_few_stories(self):
        con = mem()
        self.assertEqual(selfgrade.grade(con, NOW)["ready"], False)


class TabDiet(unittest.TestCase):
    def test_tab_views_are_counted_validated_and_tracked_since_the_first_day(self):
        usage._buf.clear()
        usage._last[0] = time.time()
        self.assertTrue(usage.tab_view("coach", NOW))
        self.assertTrue(usage.tab_view("coach", NOW))
        self.assertFalse(usage.tab_view("../etc", NOW))
        self.assertFalse(usage.tab_view("", NOW))
        self.assertFalse(usage.tab_view("x" * 40, NOW))
        usage.hit("/api/tabview", 1, now=NOW)            # the beacon request itself is not a feature use
        con = mem()
        usage.flush(con)
        con.execute("INSERT INTO uselog(day,path,n) VALUES(?,?,?)", (time.strftime("%Y-%m-%d", time.localtime(NOW - 10 * 86400)), "/api/tab/history", 1))
        tv = usage.tab_views(con, 28, NOW)
        self.assertEqual(tv["views"], {"coach": 2, "history": 1})
        self.assertEqual(tv["tracked_days"], 11)
        self.assertEqual(usage.features(con, NOW)["used"], [])           # tab rows are not API features
        self.assertEqual(usage.tab_views(mem(), 28, NOW)["tracked_days"], 0)

    def test_unknown_api_paths_share_one_row(self):
        usage._buf.clear()
        usage._last[0] = time.time()
        for i in range(30):
            usage.hit(f"/api/random{i}", 1, now=NOW)
        usage.hit("/api/" + "x" * 90, 1, now=NOW)
        self.assertEqual(list(usage._buf), [(time.strftime("%Y-%m-%d", time.localtime(NOW)), "/api/other")])


class NotifLog(unittest.TestCase):
    def setUp(self):
        import notifier
        self.n = notifier
        self.con = mem()
        self.con.executescript("CREATE TABLE notif_queue (id INTEGER PRIMARY KEY, ts INTEGER, kind TEXT, title TEXT, message TEXT, click TEXT, tags TEXT, reason TEXT);")
        self.posted = []
        self.real = notifier._post
        notifier._post = lambda cfg, title, message, click=None, tags=None: self.posted.append(title) or True

    def tearDown(self):
        self.n._post = self.real

    def test_every_attempt_is_logged_with_its_outcome(self):
        n = self.n
        self.assertEqual(n.send({}, "story", "Big one", "m", self.con), "sent")
        self.con.execute("INSERT INTO meta VALUES('notif', ?)", (json.dumps({"types": {"report": "digest", "open": "off"}}),))
        self.assertEqual(n.send({}, "report", "Weekly", "m", self.con), "queued")
        self.assertEqual(n.send({}, "open", "Opened", "m", self.con), "off")
        self.n._post = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("net"))
        with self.assertRaises(RuntimeError):
            n.send({}, "story", "Fails", "m", self.con)
        got = [tuple(r) for r in self.con.execute("SELECT kind, result FROM notif_log ORDER BY rowid")]
        self.assertEqual(got, [("story", "sent"), ("report", "queued"), ("open", "off"), ("story", "failed")])

    def test_stats_count_only_sent_and_queued_in_window_and_suggest_noisy_non_urgent_types(self):
        n = self.n
        now = int(time.time())
        n.log_send(self.con, "story", "t", "sent")
        for k in range(5):
            self.con.execute("INSERT INTO notif_log VALUES(?,?,?,?)", (now - k * 3600, "search", f"search {k}", "sent"))
        for k in range(6):
            self.con.execute("INSERT INTO notif_log VALUES(?,?,?,?)", (now - k * 3600, "status", f"outage {k}", "sent"))      # urgent: never suggested
        self.con.execute("INSERT INTO notif_log VALUES(?,?,?,?)", (now - 40 * 86400, "search", "old", "sent"))                  # outside 28 days
        self.con.execute("INSERT INTO notif_log VALUES(?,?,?,?)", (now, "search", "nope", "failed"))                            # failures are not pushes
        st = {s["kind"]: s for s in n.stats(self.con, now)}
        self.assertEqual((st["search"]["week"], st["search"]["month"], st["search"]["last_title"]), (5, 5, "search 0"))
        self.assertEqual([s["kind"] for s in n.suggest(self.con, now)], ["search"])
        self.con.execute("INSERT INTO meta VALUES('notif', ?)", (json.dumps({"types": {"search": "digest"}}),))
        self.assertEqual(n.suggest(self.con, now), [])                                                                       # already a digest


class PhoneCheck(unittest.TestCase):
    def test_record_state_and_report_line(self):
        import phonecheck
        con = mem()
        s = phonecheck.state(con)
        self.assertEqual((s["summary"]["worked"], s["summary"]["todo"]), (0, len(phonecheck.ITEMS)))
        self.assertEqual(phonecheck.report_line(con), "")
        phonecheck.record(con, "swipe", "worked", env="390x844 iPhone", now=NOW)
        s = phonecheck.record(con, "menu", "broke", note="  buttons\n do nothing ", env="390x844")
        self.assertEqual((s["summary"]["worked"], s["summary"]["broke"]), (1, 1))
        menu = next(i for i in s["items"] if i["key"] == "menu")
        self.assertEqual((menu["status"], menu["note"]), ("broke", "buttons do nothing"))
        self.assertIn("1 worked, 1 broke", phonecheck.report_line(con))
        s = phonecheck.record(con, "menu", "")                                 # tapping the same answer again clears it
        self.assertEqual(s["summary"]["broke"], 0)
        with self.assertRaises(ValueError):
            phonecheck.record(con, "nope", "worked")
        with self.assertRaises(ValueError):
            phonecheck.record(con, "swipe", "maybe")

    def test_keys_are_unique_and_every_item_has_steps_and_a_link(self):
        import phonecheck
        keys = [i["key"] for i in phonecheck.ITEMS]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(all(i["steps"] and i["link"].startswith("#") and i["title"] for i in phonecheck.ITEMS))


class LockLog(unittest.TestCase):
    def test_dated_events_are_counted_by_day_and_source_and_old_ones_dropped(self):
        import db
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "lock.log"
            now = time.time()
            p.write_text(f"{int(now)}\tjobrun:status\n{int(now) - 3600}\twatch-notify\n{int(now)}\tjobrun:status\n{int(now) - 30 * 86400}\told\nnot a line\n")
            r = db.lock_events(7, now, p)
            self.assertEqual((r["total"], r["by_source"]["jobrun:status"], "old" in r["by_source"]), (3, 2, False))
            self.assertEqual(db.lock_events(7, now, Path(d) / "missing.log")["total"], 0)


class RefreshCoverage(unittest.TestCase):
    def test_remeasures_recorded_counts_from_current_groups(self):
        con = mem()
        selfgrade.ensure(con)
        add(con, 1, "head", "A", age=2.5)
        con.execute("INSERT INTO cov_snap VALUES(1, 1, ?)", (NOW - DAY,))               # recorded when nothing was grouped yet
        add(con, 2, "dup", "B", age=2.4, group=1)
        add(con, 3, "dup", "C", age=2.3, group=1)
        add(con, 4, "old", "A", age=20)
        con.execute("INSERT INTO cov_snap VALUES(4, 1, ?)", (NOW - DAY,))               # too old: no groups to count, left alone
        self.assertEqual(selfgrade.refresh_coverage(con, NOW), 1)
        self.assertEqual(con.execute("SELECT outlets FROM cov_snap WHERE item_id=1").fetchone()[0], 3)
        self.assertEqual(con.execute("SELECT outlets FROM cov_snap WHERE item_id=4").fetchone()[0], 1)
        self.assertEqual(selfgrade.refresh_coverage(con, NOW), 0)


class Formats(unittest.TestCase):
    def _signals(self, con, shown, opened, read, kind, start):
        signals.ensure(con)
        for i in range(start, start + shown):
            add(con, i, f"{kind} {i}", kind=kind)
            con.execute("INSERT INTO signals(item_id,ts,kind) VALUES(?,?,'shown')", (i, NOW))
        for i in range(start, start + opened):
            con.execute("INSERT INTO signals(item_id,ts,kind) VALUES(?,?,'open')", (i, NOW))
        for i in range(start, start + read):
            con.execute("INSERT INTO signals(item_id,ts,kind,val) VALUES(?,?,'dwell',90)", (i, NOW))

    def test_no_weights_until_enough_data(self):
        con = mem()
        self._signals(con, 40, 10, 5, "blog", 1)
        self.assertEqual(formats.weights(con), {})
        self.assertEqual(formats.hint(con), "")

    def test_weights_favour_what_you_finish_and_stay_in_range(self):
        con = mem()
        self._signals(con, 100, 40, 30, "blog", 1)         # opened 40%, read most
        self._signals(con, 100, 4, 0, "news", 1000)        # opened 4%, read none
        self._signals(con, 20, 3, 2, "video", 2000)        # same open rate as "code" but far less data: pulled toward average
        self._signals(con, 200, 30, 20, "code", 3000)
        w = formats.weights(con)
        self.assertGreater(w["blog"], 1.25)
        self.assertLess(w["news"], 0.75)
        self.assertTrue(all(formats.LO <= v <= formats.HI for v in w.values()))
        self.assertLess(abs(w["video"] - 1.0), abs(w["code"] - 1.0))
        h = formats.hint(con)
        self.assertIn("blog", h)
        self.assertIn("news", h)

    def test_course_step_completion_counts(self):
        con = mem()
        signals.ensure(con)
        add(con, 1, "a", kind="research")
        add(con, 2, "b", kind="research")
        con.execute("INSERT INTO courses(topic,ts,steps) VALUES('t',?,?)", (NOW, json.dumps([{"kind": "story", "id": 1, "done": True}, {"kind": "story", "id": 2, "done": False}, {"kind": "term", "term": "x"}])))
        r = next(d for d in formats.stats(con) if d["kind"] == "research")
        self.assertEqual((r["steps"], r["steps_done"]), (2, 1))


class Experiments(unittest.TestCase):
    def test_assignment_is_sticky_and_balanced_then_follows_the_winner(self):
        con = mem()
        rng = random.Random(1)
        arms = [experiments.assign(con, "course_length", f"course:{i}", rng) for i in range(1, 9)]
        self.assertEqual(arms.count("short"), 4)                                            # balanced while nothing is settled
        self.assertEqual(experiments.assign(con, "course_length", "course:1", rng), arms[0])    # sticky
        con.execute("UPDATE exp_assign SET outcome=CASE arm WHEN 'short' THEN 0.9 ELSE 0.2 END WHERE exp='course_length'")
        picks = [experiments.assign(con, "course_length", f"course:{100 + i}", random.Random(i)) for i in range(60)]
        self.assertGreater(picks.count("short"), 40)                                         # mostly the winner, still some exploring
        self.assertGreater(picks.count("long"), 0)
        res = next(r for r in experiments.results(con) if r["exp"] == "course_length")
        self.assertEqual(res["lead"], "short")

    def test_off_switch_and_unknown_experiment(self):
        con = mem()
        con.execute("INSERT INTO meta VALUES('experiments_off','1')")
        self.assertEqual(experiments.assign(con, "session_size", "session:2026-01-01"), "five")
        self.assertEqual(con.execute("SELECT count(*) FROM exp_assign").fetchone()[0], 0)
        with self.assertRaises(ValueError):
            experiments.assign(con, "nope", "x")

    def test_settle_course_after_two_weeks_and_when_finished_and_when_deleted(self):
        con = mem()
        experiments.ensure(con)
        steps = lambda *d: json.dumps([{"kind": "story", "id": i, "done": x} for i, x in enumerate(d)])
        con.execute("INSERT INTO courses(id,topic,ts,steps) VALUES(1,'old',?,?)", (NOW - 15 * DAY, steps(True, False, False, False)))
        con.execute("INSERT INTO courses(id,topic,ts,steps) VALUES(2,'new',?,?)", (NOW - 2 * DAY, steps(True, False)))
        con.execute("INSERT INTO courses(id,topic,ts,steps) VALUES(3,'done',?,?)", (NOW - 1 * DAY, steps(True, True)))
        for i in (1, 2, 3, 4):
            con.execute("INSERT INTO exp_assign(exp,subject,arm,ts) VALUES('course_length',?, 'short', ?)", (f"course:{i}", NOW))
        self.assertEqual(experiments.settle(con, NOW), 2)                                    # 1 (old) and 3 (finished); 2 is too young; 4 was deleted
        out = {r["subject"]: r["outcome"] for r in con.execute("SELECT subject, outcome FROM exp_assign")}
        self.assertEqual((out["course:1"], out["course:3"], out["course:2"]), (0.25, 1.0, None))
        self.assertNotIn("course:4", out)

    def test_settle_session_share_of_planned_items(self):
        con = mem()
        experiments.ensure(con)
        con.executescript("CREATE TABLE coach_session (day TEXT, key TEXT, ts INTEGER, PRIMARY KEY (day, key));")
        yesterday = time.strftime("%Y-%m-%d", time.localtime(NOW - DAY))
        today = time.strftime("%Y-%m-%d", time.localtime(NOW))
        con.executemany("INSERT INTO coach_session VALUES(?,?,?)", [(yesterday, "a", NOW), (yesterday, "b", NOW)])
        con.execute("INSERT INTO exp_assign(exp,subject,arm,ts) VALUES('session_size',?,'three',?)", (f"session:{yesterday}", NOW))
        con.execute("INSERT INTO exp_assign(exp,subject,arm,ts) VALUES('session_size',?,'five',?)", (f"session:{today}", NOW))
        self.assertEqual(experiments.settle(con, NOW), 1)                                    # today is not over
        self.assertAlmostEqual(con.execute("SELECT outcome FROM exp_assign WHERE subject=?", (f"session:{yesterday}",)).fetchone()[0], 2 / 3)


class GateEngine(unittest.TestCase):
    """selfimprove.improve with a toy slot whose 'prompt quality' is whether it contains the word GOOD."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = selfimprove.PROMPTS
        selfimprove.PROMPTS = Path(self.tmp.name)
        self.con = mem()
        self.labels = [{"id": i, "label": "x"} for i in range(1, 31)]

    def tearDown(self):
        selfimprove.PROMPTS = self.old
        self.tmp.cleanup()

    def slot(self, n=24, propose="GOOD rules that are long enough to pass", gain_if_good=0.5, guard_ok=True, bad_rates=((0, 10), (0, 10))):
        calls = iter(bad_rates)
        ev = lambda con, text, labels, ask: {"accuracy": 0.9 if ("GOOD" in text and gain_if_good > 0) else 0.4, "errors": [{"id": 1}] if "GOOD" not in text else [], "n": len(labels), "keep_recall": 0.8}
        return selfimprove.Slot("toy", "Toy", "plain default rules that are long enough to pass validation", n, 5, lambda con, now: self.labels, ev, lambda con, t, e, a: propose,
                                lambda t: len(t) >= 20, lambda c, d: guard_ok, lambda con, lo, hi: next(calls))

    def test_waits_for_labels_then_applies_a_clear_winner_and_logs_it(self):
        reg = {"toy": self.slot(n=50)}
        self.assertEqual(selfimprove.improve(self.con, "toy", registry=reg, now=NOW)["status"], "waiting")
        reg = {"toy": self.slot()}
        r = selfimprove.improve(self.con, "toy", registry=reg, now=NOW)
        self.assertEqual((r["status"], r["gain"]), ("applied", 0.5))
        self.assertIn("GOOD", selfimprove.active("toy", "default"))
        self.assertEqual(selfimprove.history("toy")[-1]["status"], "applied")
        self.assertEqual(selfimprove.improve(self.con, "toy", registry=reg, now=NOW + DAY)["status"], "cooldown")
        self.assertEqual(selfimprove.improve(self.con, "toy", registry=reg, now=NOW + 8 * DAY)["status"], "no-new-labels")

    def test_dry_run_writes_nothing(self):
        r = selfimprove.improve(self.con, "toy", registry={"toy": self.slot()}, now=NOW, dry=True)
        self.assertEqual(r["status"], "would-apply")
        self.assertEqual(selfimprove.active("toy", "default"), "default")
        self.assertEqual(selfimprove.history("toy"), [])

    def test_no_gain_or_a_failed_guard_or_junk_proposal_is_rejected(self):
        self.assertEqual(selfimprove.improve(self.con, "toy", registry={"toy": self.slot(gain_if_good=0)}, now=NOW)["status"], "rejected")
        self.assertEqual(selfimprove.improve(self.con, "toy", registry={"toy": self.slot(guard_ok=False)}, now=NOW, force=True)["status"], "rejected")
        self.assertEqual(selfimprove.improve(self.con, "toy", registry={"toy": self.slot(propose="short")}, now=NOW, force=True)["status"], "rejected")
        self.assertEqual(selfimprove.active("toy", "default"), "default")

    def test_rollback_when_you_reject_more_after_the_change(self):
        reg = {"toy": self.slot(bad_rates=((6, 10), (1, 10)))}      # after: 6/10 rejected, before: 1/10
        selfimprove.improve(self.con, "toy", registry=reg, now=NOW)
        msg = selfimprove.check_rollback(self.con, "toy", now=NOW + 10 * DAY, registry=reg)
        self.assertIn("rolled back", msg)
        self.assertEqual(selfimprove.active("toy", "default"), "default")
        reg2 = {"toy": self.slot(bad_rates=((2, 10), (1, 10)))}     # a small wobble is not a rollback
        selfimprove.improve(self.con, "toy", registry=reg2, now=NOW + 20 * DAY, force=True)
        self.assertEqual(selfimprove.check_rollback(self.con, "toy", now=NOW + 30 * DAY, registry=reg2), "")
        self.assertIn("GOOD", selfimprove.active("toy", "default"))
        self.assertTrue(selfimprove.revert("toy"))
        self.assertEqual(selfimprove.active("toy", "default"), "default")


class PredictionSlot(unittest.TestCase):
    def test_labels_and_extraction_rules_validation(self):
        import predictions
        con = mem()
        predictions.ensure(con)
        add(con, 1, "A", age=30)
        add(con, 2, "B", age=30)
        add(con, 3, "C", age=1)
        add(con, 4, "D", age=30)
        ins = lambda i, st, ts: con.execute("INSERT INTO predictions(item_id,who,claim,due,made,status,ts) VALUES(?,?,?,?,?,?,?)", (i, "W", f"claim {i} long enough", "2027", NOW, st, ts))
        ins(1, "dismissed", NOW - 20 * DAY)
        ins(2, "hit", NOW - 20 * DAY)
        ins(3, "open", NOW - 2 * DAY)                      # too new to count as 'kept'
        ins(4, "open", NOW - 20 * DAY)                     # open for 20 days and never dropped: kept
        ins(4, "dismissed", NOW - 20 * DAY)                # ...but the same story also has a dropped one: ambiguous, left out
        labs = {l["id"]: l["label"] for l in selfimprove._pred_labels(con, NOW)}
        self.assertEqual(labs, {1: "drop", 2: "keep"})
        self.assertTrue(predictions.valid_rules(predictions.DEFAULT_RULES))
        self.assertFalse(predictions.valid_rules("Reply with JSON always, " + "x" * 90))
        self.assertFalse(predictions.valid_rules("see http://evil.example " + "x" * 90))
        self.assertFalse(predictions.valid_rules("short"))
        self.assertEqual(selfimprove.active("predictions", "d"), "d") if False else None


class ApplyRollback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        g = lambda *a: subprocess.run(["git", *a], cwd=self.root, capture_output=True, text=True, check=True)
        self.g = g
        g("init", "-q")
        g("config", "user.email", "t@example.com")
        g("config", "user.name", "T")
        (self.root / "a.py").write_text("def f():\n    return 1\n\n\nx = 1\n")
        g("add", "."), g("commit", "-q", "-m", "init")
        (self.root / "a.py").write_text("def f():\n    return 2\n\n\nx = 1\n")
        patch = g("diff").stdout
        g("checkout", "-q", "--", "a.py")
        (self.root / "proposals").mkdir()
        (self.root / "proposals" / "a-fix-20261109.patch").write_text(patch)
        (self.root / "proposals" / "a-fix-20261109.md").write_text("# Proposed fix: a.py\n\nbody\n")
        self.spawned = []

    def tearDown(self):
        self.tmp.cleanup()

    def apply(self, tests=(True, set(), "")):
        return maintainer.apply_proposal("a-fix-20261109", self.root, run_tests=lambda r: tests, spawn=lambda s, c: self.spawned.append((s, c)))

    def test_list_apply_commit_log_and_rollback(self):
        self.assertEqual(maintainer.proposals(self.root)[0]["state"], "ready")
        r = self.apply()
        self.assertEqual((r["status"], r["files"]), ("applied", ["a.py"]))
        self.assertIn("return 2", (self.root / "a.py").read_text())
        self.assertEqual(self.g("log", "--format=%s", "-1").stdout.strip(), "Self-proposed change: a-fix-20261109")
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(maintainer.proposals(self.root)[0]["state"], "applied")
        self.assertEqual(self.apply()["why"], "already applied")
        rb = maintainer.rollback_proposal("a-fix-20261109", self.root, spawn=lambda: self.spawned.append("restart"))
        self.assertEqual(rb["status"], "rolled-back")
        self.assertIn("return 1", (self.root / "a.py").read_text())
        self.assertEqual(maintainer.proposals(self.root)[0]["state"], "rolled-back")

    def test_failing_tests_undo_the_change_and_leave_no_commit(self):
        before = self.g("rev-parse", "HEAD").stdout
        r = self.apply(tests=(False, {"test_x (t.T)"}, ""))
        self.assertEqual(r["status"], "failed")
        self.assertIn("return 1", (self.root / "a.py").read_text())
        self.assertEqual(self.g("rev-parse", "HEAD").stdout, before)
        self.assertEqual(self.spawned, [])

    def test_refuses_dirty_files_bad_names_and_forbidden_paths(self):
        (self.root / "a.py").write_text("# local edit\n")
        self.assertIn("uncommitted", self.apply()["why"])
        self.g("checkout", "-q", "--", "a.py")
        self.assertEqual(maintainer.apply_proposal("../../etc/passwd", self.root)["status"], "refused")
        self.assertEqual(maintainer.apply_proposal("no-such-one", self.root)["why"], "no such proposal")
        bad = (self.root / "proposals" / "evil-20261109.patch")
        bad.write_text("--- a/config.toml\n+++ b/config.toml\n@@ -1 +1 @@\n-a\n+b\n")
        self.assertIn("not allowed", maintainer.apply_proposal("evil-20261109", self.root)["why"])

    def test_finisher_keeps_a_healthy_change_and_reverts_a_broken_one(self):
        self.apply()
        commit = self.g("rev-parse", "HEAD").stdout.strip()
        note = []
        ok = maintainer.finish("a-fix-20261109", commit, self.root, restart=lambda: None, up=lambda: True, selftest=lambda: subprocess.CompletedProcess([], 0, "selftest: 9/9 checks passed", ""), notify=lambda t, m: note.append(m))
        self.assertEqual(ok, "ok")
        self.assertIn("return 2", (self.root / "a.py").read_text())
        down = maintainer.finish("a-fix-20261109", commit, self.root, restart=lambda: None, up=lambda: False, selftest=None, notify=lambda t, m: note.append(m))
        self.assertEqual(down, "reverted")
        self.assertIn("return 1", (self.root / "a.py").read_text())
        self.assertIn("reverted automatically", note[-1])
        self.assertEqual(maintainer.proposals(self.root)[0]["state"], "rolled-back")

    def test_finisher_reverts_when_selftest_fails(self):
        self.apply()
        commit = self.g("rev-parse", "HEAD").stdout.strip()
        res = maintainer.finish("a-fix-20261109", commit, self.root, restart=lambda: None, up=lambda: True,
                                selftest=lambda: subprocess.CompletedProcess([], 1, "selftest: 8/9 checks passed; FAILED: share page", ""), notify=lambda t, m: None)
        self.assertEqual(res, "reverted")
        self.assertIn("return 1", (self.root / "a.py").read_text())


class SlowEvidence(unittest.TestCase):
    def test_route_code_finds_route_and_handler(self):
        out = maintainer.route_code("/api/coach")
        self.assertIsNotNone(out)
        self.assertEqual(out[0], "app.py")
        self.assertIn("/api/coach", out[2])
        self.assertIsNone(maintainer.route_code("/api/not-a-route"))


class LevelSlot(unittest.TestCase):
    def setUp(self):
        self.con = mem()
        for i in range(1, 7):
            add(self.con, i, f"story {i}", summary="some text about AI")
        self.con.executescript("CREATE TABLE level_gold (item_id INTEGER PRIMARY KEY, level INTEGER NOT NULL, ts INTEGER NOT NULL);")
        for i, lv in zip(range(1, 7), (1, 1, 2, 2, 3, 3)):
            self.con.execute("INSERT INTO level_gold VALUES(?,?,?)", (i, lv, NOW))

    def test_labels_eval_and_validation(self):
        import enrich
        labels = selfimprove._level_labels(self.con)
        self.assertEqual([(l["id"], l["label"]) for l in labels], list(zip(range(1, 7), (1, 1, 2, 2, 3, 3))))
        ask = lambda s, u: {"levels": [{"id": i, "level": lv} for i, lv in zip(range(1, 7), (1, 2, 2, 3, 3, 3))]}      # right on 4 of 6, within one on all
        m = selfimprove._level_eval(self.con, enrich.DEFAULT_LEVEL_DEF, labels, ask)
        self.assertEqual((m["accuracy"], m["within1"], m["n"]), (round(4 / 6, 3), 1.0, 6))
        self.assertEqual(sorted(e["id"] for e in m["errors"]), [2, 4])
        self.assertGreater(m["bias"], 0)                                                 # it ran harder than you
        self.assertTrue(enrich.valid_level_def(enrich.DEFAULT_LEVEL_DEF))
        self.assertFalse(enrich.valid_level_def("1 = a, 2 = b, 3 = c"))                  # too short
        self.assertFalse(enrich.valid_level_def(enrich.DEFAULT_LEVEL_DEF + " Reply with JSON."))
        self.assertFalse(enrich.valid_level_def(enrich.DEFAULT_LEVEL_DEF + " http://x.example"))
        self.assertFalse(enrich.valid_level_def(enrich.DEFAULT_LEVEL_DEF.replace("2 = ", "two: ")))

    def test_guard_and_live_rate(self):
        cur = {"within1": 0.9, "bias": 0.3}
        self.assertTrue(selfimprove._level_guard(cur, {"within1": 0.9, "bias": 0.1}))
        self.assertFalse(selfimprove._level_guard(cur, {"within1": 0.8, "bias": 0.1}))     # more far-off answers
        self.assertFalse(selfimprove._level_guard(cur, {"within1": 0.9, "bias": 0.7}))     # drifted much harder
        self.con.execute("UPDATE items SET level=1 WHERE id IN (1,2,3)")                   # stored levels: 1,1,1 vs yours 1,1,2 -> one miss
        self.con.execute("UPDATE items SET level=3 WHERE id IN (4,5,6)")                   # 3,3,3 vs yours 2,3,3 -> one miss
        self.assertEqual(selfimprove._level_live(self.con, NOW - 10, NOW + 10), (2, 6))
        self.assertEqual(selfimprove._level_live(self.con, NOW + 20, NOW + 30), (0, 0))

    def test_engine_runs_the_slot_end_to_end_with_a_fake_model(self):
        import tempfile
        from pathlib import Path
        tmp = tempfile.TemporaryDirectory()
        old, selfimprove.PROMPTS = selfimprove.PROMPTS, Path(tmp.name)
        try:
            for i in range(7, 47):                                                            # 40 labelled stories
                add(self.con, i, f"story {i}", summary="text")
                self.con.execute("INSERT INTO level_gold VALUES(?,?,?)", (i, 1 + i % 3, NOW))
            marker = "newcomer-friendly means plain language"

            def ask(system, user):
                if "improve the difficulty definition" in system:
                    return {"definition": "1 = a curious newcomer can follow it; " + marker + "; 2 = needs some AI background such as technical posts; 3 = expert-level material: dense papers, internals and maths"}
                want = {r[0]: r[1] for r in self.con.execute("SELECT item_id, level FROM level_gold")}
                good = marker in system
                ids = [int(x.split(" |")[0].split()[1]) for x in user.splitlines() if x.startswith("id ")]
                return {"levels": [{"id": i, "level": (want[i] if good else 2)} for i in ids]}
            reg = {"level": selfimprove.slots()["level"]}
            r = selfimprove.improve(self.con, "level", ask_json=ask, registry=reg, now=NOW, force=True)
            self.assertEqual(r["status"], "applied")
            self.assertIn(marker, selfimprove.active("level", "default"))
        finally:
            selfimprove.PROMPTS = old
            tmp.cleanup()


class SelfReport(unittest.TestCase):
    def test_features_group_purposes_and_budget_math(self):
        import selfreport
        self.assertEqual(selfreport.feature_of("enrich (backfill)"), "Story scoring and summaries")
        self.assertEqual(selfreport.feature_of("dedupe-embed"), "Duplicate grouping")
        self.assertEqual(selfreport.feature_of("predictions-check"), "Predictions")
        self.assertEqual(selfreport.feature_of("mystery"), "Other")
        con = mem()
        con.execute("CREATE TABLE usage (ts INTEGER, purpose TEXT, cost_usd REAL)")
        t = time.localtime(NOW)
        mid = int(time.mktime((t.tm_year, t.tm_mon, 1, 12, 0, 0, 0, 0, -1)))
        now = mid + 9 * 86400                                                          # the 10th, so there is a month to project
        con.executemany("INSERT INTO usage VALUES(?,?,?)", [(mid, "enrich", 3.0), (mid, "verify", 1.0), (now - 86400, "verify", 1.0), (mid - 40 * 86400, "enrich", 99.0)])
        c = selfreport.cost(con, now, budget=10)
        self.assertEqual((c["total"], c["pct_budget"], c["week"]), (5.0, 50, 1.0))
        self.assertEqual([(f["feature"], f["cost"], f["pct"]) for f in c["features"]], [("Story scoring and summaries", 3.0, 60), ("Verify this", 2.0, 40)])
        self.assertGreater(c["projected"], c["total"])

    def test_weekly_push_is_sunday_evening_and_once_per_week(self):
        import notifier
        import selfreport
        con = mem()
        con.execute("CREATE TABLE usage (ts INTEGER, purpose TEXT, cost_usd REAL)")
        sent = []
        real = notifier.send
        notifier.send = lambda cfg, kind, title, msg, con=None, **kw: sent.append((kind, title, msg)) or "sent"
        try:
            sun = time.mktime((2026, 11, 8, 18, 0, 0, 0, 0, -1))
            self.assertEqual(selfreport.ensure_weekly(con, {}, sun - 3 * 3600), 0)       # 15:00
            self.assertEqual(selfreport.ensure_weekly(con, {}, sun - 2 * 86400), 0)      # Friday
            self.assertEqual(selfreport.ensure_weekly(con, {}, sun), 1)
            self.assertEqual(selfreport.ensure_weekly(con, {}, sun + 300), 0)
            self.assertEqual(sent[0][:2], ("report", "How your app did this week"))
            self.assertIn("AI spend", sent[0][2])
            self.assertEqual(selfreport.last_report(con)["week"], "2026-W45")
        finally:
            notifier.send = real


if __name__ == "__main__":
    unittest.main()
