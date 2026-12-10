import json
import sqlite3
import time
import unittest

import numpy as np

import threads

NOW = int(time.time())
DAY = 86400


def unit(*v):
    a = np.array(v, dtype=np.float32)
    return a / np.linalg.norm(a)


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT, tags TEXT DEFAULT '[]', published INTEGER, kind TEXT DEFAULT 'news', group_id INTEGER, thread_id INTEGER)")
    return con


def add(con, i, title, age, tags=(), group=None):
    con.execute("INSERT INTO items(id,title,tags,published,group_id) VALUES(?,?,?,?,?)", (i, title, json.dumps(list(tags)), NOW - int(age * DAY), group))


class Build(unittest.TestCase):
    def setUp(self):
        self.con = mem()
        # one storyline over four days (1,2,3), one unrelated storyline sharing a vendor word (4,5), and a loner (6)
        add(self.con, 1, "Acme unveils Orion robot platform", 6, ["acme-robotics"])
        add(self.con, 2, "Acme Orion robot platform ships to first customers", 4, ["acme-robotics"])
        add(self.con, 3, "Orion robot platform recall: Acme pauses shipments", 1, ["acme-robotics"])
        add(self.con, 4, "Acme quarterly earnings beat estimates on cloud demand", 5, ["acme-robotics"])
        add(self.con, 5, "Acme earnings call: cloud demand lifts guidance", 2, ["acme-robotics"])
        add(self.con, 6, "Unrelated chip export story", 3)
        self.vec = {1: unit(1, 0, 0), 2: unit(1, .2, 0), 3: unit(1, .1, .1), 4: unit(0, 1, 0), 5: unit(0, 1, .15), 6: unit(0, 0, 1)}

    def test_vectors_keep_two_storylines_that_share_words_and_a_tag_apart(self):
        ts = sorted(sorted(t) for t in threads.build(self.con, NOW, vectors=self.vec))
        self.assertEqual(ts, [[1, 2, 3], [4, 5]])
        tid = {r["id"]: r["thread_id"] for r in self.con.execute("SELECT id, thread_id FROM items")}
        self.assertEqual((tid[1], tid[2], tid[3], tid[4], tid[5], tid[6]), (1, 1, 1, 4, 4, None))

    def test_without_vectors_the_older_word_rule_still_works(self):
        ts = threads.build(self.con, NOW, vectors={})
        self.assertTrue(any({1, 2, 3} <= set(t) for t in ts))

    def test_thread_size_is_capped_so_chains_do_not_snowball(self):
        old, threads.THREAD_MAX = threads.THREAD_MAX, 2
        try:
            ts = threads.build(self.con, NOW, vectors=self.vec)
        finally:
            threads.THREAD_MAX = old
        self.assertTrue(ts)
        self.assertTrue(all(len(t) <= 2 for t in ts))
        self.assertFalse(any({1, 2, 3} <= set(t) for t in ts))                  # the three-story storyline was split, not chained

    def test_group_members_inherit_their_heads_thread_and_stale_ids_are_cleared(self):
        add(self.con, 7, "Acme Orion robot platform shipments resume (copy)", 1, ["acme-robotics"], group=3)   # a duplicate of story 3
        self.con.execute("UPDATE items SET group_id=3 WHERE id=3")
        self.con.execute("UPDATE items SET thread_id=99 WHERE id=6")                                    # a leftover id from an earlier run
        threads.build(self.con, NOW, vectors=self.vec)
        tid = {r["id"]: r["thread_id"] for r in self.con.execute("SELECT id, thread_id FROM items")}
        self.assertEqual(tid[7], tid[3])                                                                # the member shows its head's thread
        self.assertIsNone(tid[6])
        heads = self.con.execute("SELECT count(*) FROM items WHERE thread_id=1 AND (group_id IS NULL OR group_id=id)").fetchone()[0]
        self.assertEqual(heads, 3)                                                                      # counting heads only: events, not copies


if __name__ == "__main__":
    unittest.main()
