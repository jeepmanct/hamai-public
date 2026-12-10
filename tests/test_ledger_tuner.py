import json
import sqlite3
import unittest
from unittest import mock

import ledger
import tuner

DAY = 86400
NOW = 2_000_000_000


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);")
    return con


class Moved(unittest.TestCase):
    def test_directions_and_tolerances(self):
        self.assertEqual(ledger.moved("scorer_miss", 0.90, 0.70), "better")      # lower miss = better
        self.assertEqual(ledger.moved("scorer_miss", 0.80, 0.85), "same")        # inside the 0.10 tolerance
        self.assertEqual(ledger.moved("scorer_miss", 0.80, 1.00), "worse")
        self.assertEqual(ledger.moved("open_rate", 0.30, 0.45), "better")
        self.assertEqual(ledger.moved("cost_per_story", 0.0010, 0.0007), "better")   # relative: 30% cheaper
        self.assertEqual(ledger.moved("cost_per_story", 0.0010, 0.0009), "same")
        self.assertEqual(ledger.moved("selftest_failed", 0, 1), "worse")             # any new failing check
        self.assertIsNone(ledger.moved("open_rate", None, 0.4))


class Ledger(unittest.TestCase):
    def setUp(self):
        self.con = mem()
        ledger.ensure(self.con)
        self.metrics = {"scorer_miss": 0.80, "cost_per_story": 0.0010, "selftest_failed": 0, "job_failing": 0}
        p = mock.patch.object(ledger, "metrics", side_effect=lambda con, now=None: dict(self.metrics))
        p.start()
        self.addCleanup(p.stop)

    def test_waits_then_judges_and_undoes_a_worse_cost_change(self):
        ledger.record(self.con, "cost", "scorer:lean", "scorer lean", primary="cost_per_story", guards=("scorer_miss", "selftest_failed"), now=NOW)
        self.assertEqual(ledger.settle(self.con, NOW + 3 * DAY), [])                                   # too early
        self.metrics.update(scorer_miss=1.05)                                                          # quality dropped
        with mock.patch("costcheck.adopt") as adopt:
            notes = ledger.settle(self.con, NOW + 8 * DAY)
        adopt.assert_called_once()
        self.assertEqual(adopt.call_args[0][1:3], ("scorer", "standard"))
        self.assertIn("worse", notes[0])
        row = self.con.execute("SELECT verdict, reverted FROM ledger").fetchone()
        self.assertEqual((row["verdict"], row["reverted"]), ("worse", 1))

    def test_better_same_and_missing_data(self):
        ledger.record(self.con, "cost", "scorer:lean", "cheaper", primary="cost_per_story", now=NOW)
        self.metrics.update(cost_per_story=0.0006)
        ledger.settle(self.con, NOW + 8 * DAY)
        self.assertEqual(self.con.execute("SELECT verdict FROM ledger").fetchone()[0], "better")
        self.con.execute("DELETE FROM ledger")
        ledger.record(self.con, "threshold", "dedupe_threshold:0.86", "moved", primary="grouped_share", now=NOW)      # before value is None
        ledger.settle(self.con, NOW + 15 * DAY)
        self.assertEqual(self.con.execute("SELECT verdict FROM ledger").fetchone()[0], "pending")                 # keeps waiting for data
        ledger.settle(self.con, NOW + 40 * DAY)
        self.assertEqual(self.con.execute("SELECT verdict FROM ledger").fetchone()[0], "same")                    # gives up after four weeks

    def test_info_entries_and_patch_guarded_by_selftest(self):
        ledger.record(self.con, "retire", "Some Feed", "stopped collecting", now=NOW)
        ledger.record(self.con, "patch", "fix-x", "patch", primary=None, auto=False, now=NOW)
        self.metrics.update(selftest_failed=2)
        notes = ledger.settle(self.con, NOW + 8 * DAY)
        verdicts = {r["kind"]: r["verdict"] for r in self.con.execute("SELECT kind, verdict FROM ledger")}
        self.assertEqual(verdicts, {"retire": "info", "patch": "worse"})
        self.assertIn("Self tab", notes[0])        # a hand-applied patch is flagged for you, not rolled back


class Rules(unittest.TestCase):
    def test_dedupe_rule(self):
        t = 0.86
        few = [(0.865, 1)] * 5
        self.assertIsNone(tuner.dedupe_rule(few, t)[0])
        rich = [(0.865, 1)] * 6 + [(0.87, 0)] * 10                          # 37% of the lowest band were duplicates -> lower
        self.assertEqual(tuner.dedupe_rule(rich, t)[0], 0.85)
        waste = [(0.865, 1)] * 1 + [(0.87, 0)] * 19                         # 5% -> raise
        self.assertEqual(tuner.dedupe_rule(waste, t)[0], 0.87)
        ok = [(0.865, 1)] * 3 + [(0.87, 0)] * 17                            # 15% -> leave
        self.assertIsNone(tuner.dedupe_rule(ok, t)[0])
        self.assertIsNone(tuner.dedupe_rule(rich, 0.80)[0])                 # already at the lower bound

    def test_alert_rule(self):
        self.assertIsNone(tuner.alert_rule(None, 5, 8, 0)[0])
        self.assertEqual(tuner.alert_rule(0.10, 40, 8, 0)[0], 7)
        self.assertEqual(tuner.alert_rule(0.70, 40, 8, 4)[0], 9)
        self.assertIsNone(tuner.alert_rule(0.70, 40, 8, 1)[0])              # people liked them but the cap was rarely reached
        self.assertIsNone(tuner.alert_rule(0.10, 40, 3, 0)[0])              # already at the floor


class Values(unittest.TestCase):
    def test_default_tuned_clamped_and_revert(self):
        con = mem()
        self.assertEqual(tuner.value("dedupe_threshold", con=con), 0.86)
        tuner._set(con, "dedupe_threshold", 0.5)                            # outside the bounds: clamped
        self.assertEqual(tuner.value("dedupe_threshold", con=con), 0.80)
        tuner._set(con, "alert_daily_max", 6)
        self.assertEqual(tuner.value("alert_daily_max", con=con), 6)
        tuner.revert(con, "alert_daily_max", 8.0)
        self.assertEqual(tuner.value("alert_daily_max", con=con), 8)

    def test_run_moves_one_step_and_records_in_the_ledger(self):
        con = mem()
        con.executescript("CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT, alerted INTEGER DEFAULT 0, published INTEGER, group_id INTEGER);"
                          "CREATE TABLE notif_log (ts INTEGER, kind TEXT, title TEXT, result TEXT);")
        ledger.ensure(con)
        tuner.ensure(con)
        con.executemany("INSERT INTO tune_cases VALUES('dedupe',?,?,?)", [(NOW - DAY, 0.865, 1)] * 6 + [(NOW - DAY, 0.87, 0)] * 10)
        with mock.patch.object(ledger, "metrics", return_value={}), mock.patch.object(ledger, "push_engagement", return_value=None):
            notes = tuner.run(con, now=NOW)
            self.assertIn("0.86 -> 0.85", notes[0])
            self.assertEqual(tuner.value("dedupe_threshold", con=con), 0.85)
            self.assertEqual(con.execute("SELECT kind, ref FROM ledger").fetchone()["ref"], "dedupe_threshold:0.86")
            tuner.run(con, now=NOW + 2 * DAY)                                    # one step a week
            self.assertEqual(tuner.value("dedupe_threshold", con=con), 0.85)


if __name__ == "__main__":
    unittest.main()


class Pushes(unittest.TestCase):
    def test_only_stories_really_pushed_count_not_baselined_ones(self):
        con = mem()
        con.executescript("""CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT, published INTEGER, group_id INTEGER, alerted INTEGER DEFAULT 0, saved INTEGER DEFAULT 0);
            CREATE TABLE notif_log (ts INTEGER, kind TEXT, title TEXT, result TEXT);
            CREATE TABLE signals (item_id INTEGER, ts INTEGER, kind TEXT, val INTEGER DEFAULT 0, day TEXT DEFAULT '');
            CREATE TABLE feedback (item_id INTEGER, vote INTEGER, ts INTEGER);""")
        for i in range(1, 41):       # 40 stories flagged alerted, but only the first 20 were really pushed
            con.execute("INSERT INTO items(id,title,published,alerted) VALUES(?,?,?,1)", (i, f"story {i}", NOW - DAY))
            if i <= 20:
                con.execute("INSERT INTO notif_log VALUES(?,?,?,?)", (NOW - DAY, "story", f"story {i}", "sent"))
        con.execute("INSERT INTO notif_log VALUES(?,?,?,?)", (NOW - DAY, "status", "story 30", "sent"))        # another kind of push: ignored
        for i in range(1, 6):
            con.execute("INSERT INTO signals(item_id,ts,kind) VALUES(?,?,'open')", (i, NOW))
        self.assertEqual(len(ledger.pushed_ids(con, NOW)), 20)
        self.assertEqual(ledger.push_engagement(con, NOW), 5 / 20)
