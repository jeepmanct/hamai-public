"""Viewers rating the answer-key sample: kept per link, never in the owner's gold labels, and the scorer's / owner's scores never sent out."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import share


class Fake:
    def __init__(self):
        self.sent = None

    def send(self, code, body, ctype, extra=None):
        self.sent = (code, json.loads(body))


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE gold (item_id INTEGER PRIMARY KEY, score INTEGER, ts INTEGER, haiku INTEGER NOT NULL)")
    for i, (mine, haiku) in enumerate([(3, 3), (2, 4), (4, 4), (1, 2), (5, 5), (3, 2), (2, 2)], 1):
        con.execute("INSERT INTO gold VALUES(?,?,0,?)", (i, mine, haiku))
    return con


class Rate(unittest.TestCase):
    def setUp(self):
        share._hits.clear()
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = mock.patch.object(share, "STATE_FILE", Path(d.name) / "state.json")
        p.start()
        self.addCleanup(p.stop)
        self.con = mem()
        # what the app hands the share server: the sample with the OWNER's score still attached (as gold.items() does) - it must be overwritten
        share._handlers["_gold_items"] = lambda: [{"id": i, "title": f"t{i}", "score": 5} for i in range(1, 8)]

    def post(self, body, link=None, lid="A"):
        h = Fake()
        with mock.patch.object(share.db, "connect", return_value=self.con):
            share.rate_post(h, link or {"id": lid, "tabs": []}, body, "9.9.9.9")
        return h.sent

    def test_rating_is_stored_per_link_and_returned_as_the_viewers_own(self):
        code, stats = self.post({"id": 2, "score": 4})
        self.assertEqual((code, stats["answered"], stats["rated"]), (200, 1, 1))
        items = {i["id"]: i["score"] for i in share.rate_payload("A")["items"]}
        self.assertEqual((items[2], items[1]), (4, None))          # the owner's 5 never leaks; unrated shows as unanswered
        self.assertTrue(all(i["score"] is None for i in share.rate_payload("B")["items"]))

    def test_not_ai_counts_as_answered_not_rated(self):
        _, stats = self.post({"id": 3, "score": -1})
        self.assertEqual((stats["answered"], stats["rated"], stats["not_ai"]), (1, 0, 1))

    def test_owner_gold_labels_are_untouched(self):
        self.post({"id": 1, "score": 5})
        self.assertEqual(self.con.execute("SELECT score FROM gold WHERE item_id=1").fetchone()[0], 3)

    def test_bad_input(self):
        self.assertEqual(self.post({"id": 1, "score": 0})[0], 400)
        self.assertEqual(self.post({"id": 1, "score": 6})[0], 400)
        self.assertEqual(self.post({"id": "x", "score": 3})[0], 400)
        self.assertEqual(self.post({"id": 99, "score": 3})[0], 404)

    def test_tab_restricted_link(self):
        self.assertEqual(self.post({"id": 1, "score": 3}, link={"id": "A", "tabs": ["news"]})[0], 403)
        self.assertEqual(self.post({"id": 1, "score": 3}, link={"id": "A", "tabs": ["rate"]})[0], 200)

    def test_changing_a_rating_replaces_it(self):
        self.post({"id": 1, "score": 2})
        self.post({"id": 1, "score": 5})
        self.assertEqual(share.rate_state("A"), {1: 5})

    def test_crowd_compares_the_average_with_you_and_the_scorer(self):
        for lid, scores in (("A", [3, 2, 4, 1, 5, 3, 2]), ("B", [3, 4, 4, 1, 5, 3, 2])):
            for i, sc in enumerate(scores, 1):
                share.set_rating(lid, i, sc)
        out = share.crowd(self.con)
        self.assertEqual((out["raters"], out["ratings"], out["stories"]), (2, 14, 7))
        self.assertEqual(out["vs_you"]["n"], 7)
        self.assertIn("within1", out["vs_scorer"])

    def test_crowd_with_no_ratings(self):
        self.assertEqual(share.crowd(self.con), {"raters": 0, "ratings": 0, "stories": 0, "pooled": 0})

    def test_rate_and_gold_are_not_public_api(self):
        self.assertNotIn("gold", share.PUBLIC_API)


if __name__ == "__main__":
    unittest.main()


class Pool(unittest.TestCase):
    def setUp(self):
        import gold
        self.gold = gold
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.execute("CREATE TABLE gold (item_id INTEGER PRIMARY KEY, score INTEGER, ts INTEGER, haiku INTEGER NOT NULL)")
        for i in range(1, 31):     # 1-25 rated by the owner (score 3), 26-30 not rated yet
            self.con.execute("INSERT INTO gold VALUES(?,?,0,3)", (i, 3 if i <= 25 else None))

    def test_refuses_without_enough_overlap(self):
        n, msg = self.gold.pool_viewers(self.con, {i: [3, 3] for i in range(1, 10)})
        self.assertEqual(n, 0)
        self.assertIn("Not enough overlap", msg)

    def test_refuses_when_viewers_disagree_with_you(self):
        n, msg = self.gold.pool_viewers(self.con, {**{i: [5, 5] for i in range(1, 26)}, 26: [4, 4]})
        self.assertEqual(n, 0)
        self.assertIn("only", msg)
        self.assertIsNone(self.con.execute("SELECT score FROM gold WHERE item_id=26").fetchone()[0])

    def test_pools_only_unrated_stories_with_two_raters_and_can_undo(self):
        ratings = {**{i: [3, 4] for i in range(1, 26)}, 26: [4, 5], 27: [2, 2], 28: [5], 29: [1, 1]}
        n, _ = self.gold.pool_viewers(self.con, ratings)
        got = dict(self.con.execute("SELECT item_id, score FROM gold WHERE item_id>=26").fetchall())
        self.assertEqual((n, got[26], got[27], got[28], got[30]), (3, 4, 2, None, None))   # 4.5 rounds to 4 (banker's), single rater skipped
        self.assertEqual(self.con.execute("SELECT score FROM gold WHERE item_id=1").fetchone()[0], 3)   # your own labels untouched
        self.assertEqual(self.gold.unpool_viewers(self.con), 3)
        self.assertEqual(self.con.execute("SELECT count(*) FROM gold WHERE score IS NULL").fetchone()[0], 5)
