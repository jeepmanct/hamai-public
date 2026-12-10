import sqlite3
import unittest
from unittest import mock

import teach

NOW = 2_000_000_000


def mem(n=40):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""CREATE TABLE items (id INTEGER PRIMARY KEY, importance INTEGER, category TEXT, group_id INTEGER, published INTEGER, enriched INTEGER DEFAULT 2,
                         kind TEXT DEFAULT 'news', saved INTEGER DEFAULT 0);
        CREATE TABLE feedback (item_id INTEGER, vote INTEGER, ts INTEGER);
        CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE gold (item_id INTEGER PRIMARY KEY, score INTEGER, ts INTEGER, haiku INTEGER NOT NULL);
        CREATE TABLE recall_audit (k TEXT PRIMARY KEY, status TEXT, item_id INTEGER);""")
    for i in range(1, n + 1):
        con.execute("INSERT INTO items(id, importance, category, published) VALUES(?,?,?,?)", (i, 1 + i % 5, f"c{i % 6}", NOW - 3600))
    return con


class Teach(unittest.TestCase):
    def test_adds_a_few_varied_stories_once_a_day(self):
        con = mem()
        n = teach.run(con, now=NOW)
        self.assertEqual(n, teach.PER_DAY)
        rows = con.execute("SELECT g.item_id, g.score, g.haiku, i.category, i.importance FROM gold g JOIN items i ON i.id=g.item_id").fetchall()
        self.assertTrue(all(r["score"] is None and r["haiku"] == r["importance"] for r in rows))
        cats = [r["category"] for r in rows]
        self.assertTrue(all(cats.count(c) <= teach.MAX_PER_CATEGORY for c in cats))
        self.assertEqual(teach.run(con, now=NOW + 100), 0)                           # already did today
        self.assertEqual(teach.run(con, now=NOW + 86400 + 100), teach.PER_DAY)       # tomorrow again

    def test_does_not_bury_you_in_a_backlog(self):
        con = mem()
        import gold
        gold.ensure(con)
        for i in range(1, teach.MAX_PENDING - 1):
            con.execute("INSERT INTO gold(item_id, score, ts, haiku, pick) VALUES(?,NULL,1,3,'active')", (i,))
        self.assertEqual(teach.run(con, now=NOW), 2)                                 # only room for two more
        self.assertEqual(teach.run(con, now=NOW + 86400 + 5), 0)                     # queue is full

    def test_an_old_random_backlog_does_not_block_chosen_questions(self):
        con = mem()
        import gold
        gold.ensure(con)
        for i in range(1, teach.MAX_PENDING + 10):
            con.execute("INSERT INTO gold(item_id, score, ts, haiku) VALUES(?,NULL,1,3)", (i,))     # pick NULL = old random sample
        self.assertEqual(teach.run(con, now=NOW), teach.PER_DAY)

    def test_recall_misses_come_first_and_rated_or_voted_stories_are_skipped(self):
        con = mem()
        con.execute("INSERT INTO recall_audit VALUES('a','low',17)")
        con.execute("INSERT INTO gold VALUES(18, 4, 1, 3)")
        con.execute("INSERT INTO feedback VALUES(19, 1, 1)")
        con.execute("UPDATE items SET saved=1 WHERE id=20")
        order = [r["id"] for r in teach.candidates(con, NOW)]
        self.assertEqual(order[0], 17)
        self.assertFalse({18, 19, 20} & set(order))

    def test_taste_disagreement_raises_priority(self):
        con = mem()
        with mock.patch("taste.predict", return_value={5: 0.99, 6: 0.5}):             # item 5 scored 1 star but the model loves it
            con.execute("UPDATE items SET importance=1 WHERE id=5")
            con.execute("UPDATE items SET importance=3 WHERE id=6")
            order = [r["id"] for r in teach.candidates(con, NOW)]
        self.assertEqual(order[0], 5)

    def test_one_story_per_duplicate_group(self):
        con = mem(10)
        con.execute("UPDATE items SET group_id=1 WHERE id IN (2,3,4,5)")
        con.execute("INSERT INTO gold VALUES(1, NULL, 1, 3)")                        # group 1's primary is already queued: the whole group is out
        ids = {r["id"] for r in teach.candidates(con, NOW)}
        self.assertFalse(ids & {1, 2, 3, 4, 5})

    def test_dry_run_writes_nothing(self):
        con = mem()
        self.assertEqual(teach.run(con, dry=True, now=NOW), teach.PER_DAY)
        self.assertEqual(con.execute("SELECT count(*) FROM gold").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
