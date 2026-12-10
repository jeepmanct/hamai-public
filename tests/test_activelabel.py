import sqlite3
import unittest
from unittest import mock

import numpy as np

import activelabel
import gold

NOW = 2_000_000_000


def vec(angle):
    return np.array([np.cos(angle), np.sin(angle), 0.0], dtype=np.float32)


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""CREATE TABLE items (id INTEGER PRIMARY KEY, importance INTEGER, category TEXT, group_id INTEGER, published INTEGER, enriched INTEGER DEFAULT 2,
                         kind TEXT DEFAULT 'news', title TEXT DEFAULT 't', snippet TEXT DEFAULT '');""")
    return con


def fill(con, vecs):
    """40 rated stories: angle 0 cluster rated 5, angle 1.2 cluster rated 1. Then unrated ones from `vecs` {id: (importance, angle, category)}."""
    gold.ensure(con)
    for i in range(1, 41):
        a = 0.0 if i <= 20 else 1.2
        con.execute("INSERT INTO items(id, importance, category, published) VALUES(?,?,?,?)", (i, 3, "news", NOW - 100))
        con.execute("INSERT INTO gold(item_id, score, ts, haiku) VALUES(?,?,?,?)", (i, 5 if i <= 20 else 1, NOW, 3))
        VECS[i] = vec(a + (i % 5) * 0.01)
    for i, (imp, ang, cat) in vecs.items():
        con.execute("INSERT INTO items(id, importance, category, published) VALUES(?,?,?,?)", (i, imp, cat, NOW - 100))
        VECS[i] = vec(ang)


VECS = {}


class Active(unittest.TestCase):
    def setUp(self):
        VECS.clear()
        p = mock.patch.object(activelabel.taste, "load_vectors", side_effect=lambda con, ids: {i: VECS[i] for i in ids if i in VECS})
        p.start()
        self.addCleanup(p.stop)

    def test_needs_enough_ratings(self):
        con = mem()
        gold.ensure(con)
        self.assertEqual(activelabel.candidates(con, now=NOW), [])
        self.assertEqual(activelabel.top_up(con, 3, now=NOW), 0)

    def test_picks_where_scorer_disagrees_with_neighbours(self):
        con = mem()
        # 100: scorer says 1 but it sits among stories you rated 5 -> informative.  101: scorer says 5, neighbours 5 -> boring.
        fill(con, {100: (1, 0.02, "news"), 101: (5, 0.03, "news")})
        got = activelabel.pick(con, 2, now=NOW)
        self.assertEqual(got[0]["id"], 100)
        self.assertGreater(got[0]["disagreement"], 3)
        self.assertTrue(all(g["id"] != 101 or g["score"] < got[0]["score"] for g in got))

    def test_diverse_and_tagged_active(self):
        con = mem()
        fill(con, {100: (1, 0.02, "news"), 101: (1, 0.021, "news"), 102: (5, 1.19, "news")})   # 100 and 101 are the same event
        n = activelabel.top_up(con, 2, now=NOW)
        self.assertEqual(n, 2)
        ids = {r[0] for r in con.execute("SELECT item_id FROM gold WHERE pick='active'")}
        self.assertFalse({100, 101} <= ids)                     # not both copies
        self.assertEqual(activelabel.top_up(con, 2, now=NOW), 0)  # already waiting

    def test_never_re_asks_rated_or_grouped_stories(self):
        con = mem()
        fill(con, {100: (1, 0.02, "news")})
        con.execute("INSERT INTO items(id, importance, category, group_id, published) VALUES(103, 1, 'news', 1, ?)", (NOW - 50,))   # same group as a rated story
        VECS[103] = vec(0.02)
        ids = [c["id"] for c in activelabel.candidates(con, now=NOW)]
        self.assertIn(100, ids)
        self.assertNotIn(103, ids)
        self.assertNotIn(1, ids)

    def test_active_picks_stay_out_of_plain_agreement_stats(self):
        con = mem()
        fill(con, {})
        before = gold.stats(con)["all"]["n"]
        con.execute("INSERT INTO items(id, importance, category, published) VALUES(200, 1, 'news', ?)", (NOW,))
        con.execute("INSERT INTO gold(item_id, score, ts, haiku, pick) VALUES(200, 5, ?, 1, 'active')", (NOW,))
        self.assertEqual(gold.stats(con)["all"]["n"], before)
        s = activelabel.stats(con)
        self.assertEqual(s["active"]["n"], 1)
        self.assertEqual(s["active"]["big_miss"], 1)
        self.assertEqual(s["random"]["n"], 40)


if __name__ == "__main__":
    unittest.main()
