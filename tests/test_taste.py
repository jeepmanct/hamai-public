import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

import taste

D = 16


def unit(v):
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v)


def world(n_each=30, separable=True, seed=1):
    """Items 1..n liked-ish (cluster A) and n+1..2n disliked-ish (cluster B), with embeddings; the liked ones are thumbs-up, the others thumbs-down."""
    rng = np.random.default_rng(seed)
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""CREATE TABLE items (id INTEGER PRIMARY KEY, saved INTEGER DEFAULT 0, published INTEGER, enriched INTEGER DEFAULT 2);
        CREATE TABLE embeddings (item_id INTEGER PRIMARY KEY, h TEXT, model TEXT, vec BLOB);
        CREATE TABLE feedback (item_id INTEGER, vote INTEGER, ts INTEGER);
        CREATE TABLE gold (item_id INTEGER PRIMARY KEY, score INTEGER, ts INTEGER, haiku INTEGER);""")
    a, b = np.zeros(D), np.zeros(D)
    a[0], b[1] = 1, 1
    now = int(time.time())
    for i in range(1, 2 * n_each + 1):
        liked = i <= n_each
        centre = a if liked else b
        v = unit(centre * (3 if separable else 0.0) + rng.normal(size=D))
        con.execute("INSERT INTO items(id, published) VALUES(?,?)", (i, now))
        con.execute("INSERT INTO embeddings VALUES(?,?,?,?)", (i, "h", "m", v.tobytes()))
        con.execute("INSERT INTO feedback VALUES(?,?,?)", (i, 1 if liked else -1, now))
    return con


class Maths(unittest.TestCase):
    def test_auc(self):
        y = np.array([1, 1, 0, 0])
        self.assertEqual(taste.auc(np.array([.9, .8, .2, .1]), y), 1.0)
        self.assertEqual(taste.auc(np.array([.1, .2, .8, .9]), y), 0.0)
        self.assertEqual(taste.auc(np.array([.5, .5, .5, .5]), y), 0.5)
        self.assertEqual(taste.auc(np.array([.5, .5]), np.array([1, 1])), 0.5)

    def test_fit_separates_two_clusters(self):
        con = world()
        ex = taste.examples(con)
        vec = taste.load_vectors(con, ex)
        ids = sorted(ex)
        X = np.stack([vec[i] for i in ids])
        y = np.array([ex[i][0] for i in ids])
        w = np.ones(len(ids))
        b, b0 = taste.fit(X, y, w)
        self.assertGreater(taste.auc(X @ b + b0, y), 0.95)
        self.assertGreater(taste.cross_val_auc(X, y, w), 0.9)


class Train(unittest.TestCase):
    def test_learns_when_there_is_a_pattern(self):
        r = taste.train(world())
        self.assertEqual(r["status"], "ok")
        self.assertGreater(r["auc"], 0.9)
        self.assertEqual((r["n_pos"], r["n_neg"]), (30, 30))

    def test_refuses_to_trust_noise(self):
        r = taste.train(world(separable=False))
        self.assertNotEqual(r["status"], "ok")
        self.assertIn("not predictive", r["status"])

    def test_needs_enough_of_each_kind(self):
        r = taste.train(world(n_each=taste.MIN_EACH - 1))
        self.assertEqual(r["status"], "not enough examples yet")
        self.assertIsNone(r["auc"])

    def test_example_strengths(self):
        con = world(n_each=3)
        con.execute("UPDATE items SET saved=1 WHERE id=4")                 # saved overrides a thumbs-down? no: same weight, first writer stays
        con.execute("INSERT INTO gold VALUES(5, 5, 1, 3)")                  # rated 5 beats nothing new (already thumbs-down at weight 1): ties keep the first
        con.execute("INSERT INTO gold VALUES(100, -1, 1, 3)")               # not about AI -> disliked
        ex = taste.examples(con)
        self.assertEqual(ex[100], (0, 1.0))
        self.assertEqual(ex[1], (1, 1.0))


class Adjust(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = mock.patch.object(taste, "MODEL", Path(d.name) / "m.json")
        p.start()
        self.addCleanup(p.stop)

    def test_adjustments_only_from_a_validated_model_and_stay_in_range(self):
        con = world()
        self.assertEqual(taste.adjust(con, 0), {})                           # no model yet
        res = taste.train(con)
        taste.save(res)
        adj = taste.adjust(con, 0)
        self.assertTrue(adj)
        self.assertLessEqual(max(abs(a) for a, _ in adj.values()), taste.TASTE_MAX + 1e-9)
        liked_mean = np.mean([adj[i][0] for i in range(1, 31) if i in adj])
        disliked_mean = np.mean([adj[i][0] for i in range(31, 61) if i in adj])
        self.assertGreater(liked_mean, 0)
        self.assertLess(disliked_mean, 0)
        res["status"] = "not predictive enough yet"
        taste.save(res)
        self.assertEqual(taste.adjust(con, 0), {})                           # a model that failed validation is never used
        self.assertEqual(taste.state()["status"], "not predictive enough yet")


if __name__ == "__main__":
    unittest.main()
