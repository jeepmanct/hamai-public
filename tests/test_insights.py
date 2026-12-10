import sqlite3
import time
import unittest

import app
import predictions
import sourcehealth

NOW = 2_000_000_000


class Coverage(unittest.TestCase):
    def test_first_outlet_and_head_start(self):
        item = {"source": "B", "published": NOW + 7200}
        c = app.coverage_of(item, [{"source": "A", "published": NOW}, {"source": "C", "published": NOW + 9000}])
        self.assertEqual((c["first"], c["head"], c["n"]), ("A", 120, 3))

    def test_solo_story_has_no_coverage(self):
        self.assertIsNone(app.coverage_of({"source": "A", "published": NOW}, []))
        self.assertIsNone(app.coverage_of({"source": "A", "published": NOW}, [{"source": "A", "published": NOW + 5}]))


class Verdicts(unittest.TestCase):
    base = dict(retired=False, last_error="", n7=5, n30=20, rated=20, signal=0.3, groups=0, firsts=0, lag=0, scoops=0)

    def v(self, **kw):
        return sourcehealth.verdict({**self.base, **kw})[0]

    def test_order_of_urgency(self):
        self.assertEqual(self.v(), "healthy")
        self.assertEqual(self.v(retired=True, last_error="x"), "retired")
        self.assertEqual(self.v(last_error="boom", n30=0), "failing")
        self.assertEqual(self.v(n30=0, n7=0), "silent")
        self.assertEqual(self.v(n7=0), "stalled")
        self.assertEqual(self.v(n7=0, n30=3), "healthy")      # a slow feed is not a stalled one
        self.assertEqual(self.v(groups=20, firsts=0, lag=9), "copy-cat")
        self.assertEqual(self.v(signal=0.0), "low value")
        self.assertEqual(self.v(scoops=4), "scoop")


class Score(unittest.TestCase):
    def world(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        predictions.ensure(con)
        rows = [("Ann", "2026-12-01", NOW - 10 * 86400, "hit"), ("Ann", "2027-06-30", NOW - 86400, "miss"), ("Bob", "2026-01-05", NOW - 90 * 86400, "hit"),
                ("Bob", "2999-01-01", NOW, "open"), ("Cy", "2020-01-01", NOW, "open"), ("Di", "2026-12-01", NOW, "dismissed"), ("Ed", "2026-12-01", NOW, "unclear")]
        for n, (w, due, made, st) in enumerate(rows):
            con.execute("INSERT INTO predictions(item_id,who,claim,due,made,status,ts) VALUES(?,?,?,?,?,?,?)", (n, w, "c", due, made, st, made))
        return con

    def test_counts_and_rates(self):
        s = predictions.scoreboard(self.world(), NOW)
        self.assertEqual((s["hit"], s["miss"], s["open"], s["overdue"], s["dropped"], s["unclear"]), (2, 1, 1, 1, 1, 1))
        self.assertEqual(s["rate"], 0.67)
        self.assertEqual({b["who"]: b["rate"] for b in s["by_who"]}, {"Ann": 0.5, "Bob": 1.0})
        self.assertEqual(sum(h["hit"] + h["miss"] for h in s["by_horizon"]), 3)

    def test_empty_has_no_rate(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        s = predictions.scoreboard(con, NOW)
        self.assertIsNone(s["rate"])
        self.assertEqual(s["by_who"], [])


if __name__ == "__main__":
    unittest.main()
