import json
import sqlite3
import time
import unittest

import finder_roi

NOW = 2_000_000_000


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE discoveries (id INTEGER PRIMARY KEY, kind TEXT, key TEXT, extra TEXT, status TEXT, ts INTEGER)")
    return con


def add(con, n, kind, key, status, extra="", ts=NOW - 86400):
    for _ in range(n):
        con.execute("INSERT INTO discoveries(kind,key,extra,status,ts) VALUES(?,?,?,?,?)", (kind, key, extra, status, ts))


class Finders(unittest.TestCase):
    def test_finder_names(self):
        self.assertEqual(finder_roi.finder_of("agent", "npm:x", json.dumps({"src": "npm"})), "npm")
        self.assertEqual(finder_roi.finder_of("source", "recall:site.example", "https://site.example/feed"), "recall")
        self.assertEqual(finder_roi.finder_of("model", "", ""), "model")
        self.assertEqual(finder_roi.finder_of("agent", "bad", "{broken"), "bad")

    def test_stats_and_throttle(self):
        con = mem()
        add(con, 2, "agent", "gh:a", "accepted", '{"src": "gh"}')
        add(con, 40, "agent", "gh:a", "dismissed", '{"src": "gh"}')
        add(con, 20, "agent", "npm:a", "accepted", '{"src": "npm"}')
        add(con, 5, "agent", "npm:a", "dismissed", '{"src": "npm"}')
        add(con, 40, "obscure", "x:a", "dismissed", '{"src": "zen"}', ts=NOW - 90 * 86400)       # outside the window
        s = finder_roi.stats(con, NOW)
        self.assertEqual(set(s), {("agent", "gh"), ("agent", "npm")})
        self.assertEqual((s[("agent", "gh")]["accepted"], s[("agent", "gh")]["judged"]), (2, 42))
        self.assertAlmostEqual(s[("agent", "npm")]["rate"], 0.8)
        self.assertEqual(finder_roi.throttled_set(con, NOW), set())                                # 2/42 = 4.8%: above the 3% line
        add(con, 40, "agent", "gh:a", "dismissed", '{"src": "gh"}')
        self.assertEqual(finder_roi.throttled_set(con, NOW), {("agent", "gh")})                    # 2/82 = 2.4%: noise, throttled

    def test_few_judged_finds_are_never_throttled(self):
        con = mem()
        add(con, 29, "agent", "pypi:a", "dismissed", '{"src": "pypi"}')
        self.assertEqual(finder_roi.throttled_set(con, NOW), set())

    def test_gate_lets_only_the_best_finds_of_a_throttled_finder_through(self):
        con = mem()
        add(con, 40, "obscure", "gh:a", "dismissed", '{"src": "gh"}', ts=int(time.time()) - 86400)
        finder_roi._cache.update(ts=0, throttled=set())
        self.assertFalse(finder_roi.allowed(con, "obscure", "gh:new", '{"src": "gh"}', 6))
        self.assertTrue(finder_roi.allowed(con, "obscure", "gh:new", '{"src": "gh"}', 8))
        self.assertTrue(finder_roi.allowed(con, "agent", "npm:new", '{"src": "npm"}', 3))           # other finders unaffected
        finder_roi._cache.update(ts=0, throttled=set())


if __name__ == "__main__":
    unittest.main()
