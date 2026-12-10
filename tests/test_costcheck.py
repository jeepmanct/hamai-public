import json
import sqlite3
import unittest
from unittest import mock

import costcheck


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
    return con


class Verdict(unittest.TestCase):
    base = {"cost": 0.0100, "miss": 0.80, "w1": 0.85, "noise": 0.03}

    def test_cheaper_and_within_noise_is_recommended(self):
        v = costcheck.verdict({"standard": self.base, "lean": {"cost": 0.0070, "miss": 0.82, "w1": 0.84}}, "standard", "scorer")
        self.assertEqual(v["recommend"], "lean")

    def test_worse_quality_is_rejected_even_if_cheaper(self):
        v = costcheck.verdict({"standard": self.base, "lean": {"cost": 0.0050, "miss": 1.10, "w1": 0.70}}, "standard", "scorer")
        self.assertIsNone(v["recommend"])
        self.assertFalse(v["ok"]["lean"][0])

    def test_barely_cheaper_is_not_worth_it(self):
        v = costcheck.verdict({"standard": self.base, "no-article": {"cost": 0.0095, "miss": 0.80, "w1": 0.85}}, "standard", "scorer")
        self.assertIsNone(v["recommend"])
        self.assertIn("only 5% cheaper", v["ok"]["no-article"][1])

    def test_noise_widens_the_tolerance(self):
        noisy = dict(self.base, noise=0.20)
        v = costcheck.verdict({"standard": noisy, "lean": {"cost": 0.006, "miss": 0.95, "w1": 0.85}}, "standard", "scorer")
        self.assertEqual(v["recommend"], "lean")       # 0.15 worse, but two identical runs differ by 0.20


class Scorer(unittest.TestCase):
    def rows(self, n=50):
        return [{"id": i, "mine": 1 + i % 5, "snippet": "x", "kind": "news", "title": "t", "source": "s", "url": "u"} for i in range(1, n + 1)], {i: 1 + i % 3 for i in range(1, 21)}

    def test_runs_every_variant_and_recommends_the_cheap_equal_one(self):
        rows, lvl = self.rows()
        def fake(rows_, system, leads):
            lean = "reason" not in system.split("Reply with ONLY")[0]
            return {r["id"]: (r["mine"], lvl.get(r["id"], 1)) for r in rows_}, (0.0006 if lean else 0.0010) * len(rows_), 0
        with mock.patch("enrich.prefetch_leads", return_value={}):
            out = costcheck.run_scorer(mem(), rows, lvl, score=fake)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(set(out["variants"]), {"standard", "lean", "no-article"})
        self.assertEqual(out["recommend"], "lean")                         # same quality as the baseline and 40% cheaper (no-article costs the same, so it is not)

    def test_needs_enough_labels(self):
        rows, lvl = self.rows(10)
        self.assertIn("needs 40", costcheck.run_scorer(mem(), rows, lvl, score=lambda *a: ({}, 0, 0))["status"])


class InUse(unittest.TestCase):
    def test_adopt_log_and_auto_revert(self):
        con = mem()
        with mock.patch.object(costcheck, "_log") as log, mock.patch.object(costcheck, "choices", wraps=costcheck.choices):
            con.execute("INSERT INTO meta VALUES('costcheck', ?)", (json.dumps({"scorer": {"variants": {"lean": {}}}}),))
            self.assertEqual(costcheck.choices(con), {})
            costcheck.adopt(con, "scorer", "lean")
            self.assertEqual(costcheck.choices(con), {"scorer": "lean"})
            with self.assertRaises(ValueError):
                costcheck.adopt(con, "scorer", "made-up")
            note = costcheck.review_in_use(con, "scorer", {"status": "ok", "ok": {"lean": [False, "quality drops beyond the noise"]}})
            self.assertIn("went back", note)
            self.assertEqual(costcheck.choices(con), {"scorer": "standard"})
            self.assertTrue(log.called)

    def test_a_variant_that_just_became_less_cheap_is_not_reverted(self):
        con = mem()
        with mock.patch.object(costcheck, "_log"):
            con.execute("INSERT INTO meta VALUES('costcheck', ?)", (json.dumps({"scorer": {"variants": {"lean": {}}}}),))
            costcheck.adopt(con, "scorer", "lean")
            self.assertEqual(costcheck.review_in_use(con, "scorer", {"status": "ok", "ok": {"lean": [False, "only 4% cheaper"]}}), "")


if __name__ == "__main__":
    unittest.main()
