import sqlite3
import time
import unittest
from unittest import mock

import numpy as np

import semantic

AXES = {"cat": 0, "car": 1, "pizza": 2}


def fake_embed(texts, query=False):
    out = np.zeros((len(texts), 3), dtype=np.float32)
    for i, t in enumerate(texts):
        for w, k in AXES.items():
            if w in t.lower():
                out[i, k] = 1
        if not out[i].any():
            out[i, 2] = 0.01
    n = np.linalg.norm(out, axis=1, keepdims=True)
    return out / n


class Sem(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.executescript("""CREATE TABLE items(id INTEGER PRIMARY KEY,title,summary,snippet,tags,published,saved INTEGER DEFAULT 0);
            CREATE TABLE feedback(item_id INTEGER PRIMARY KEY, vote INTEGER);
            CREATE TABLE notes(id INTEGER PRIMARY KEY,item_id,quote,note,ts);
            CREATE TABLE articles(item_id INTEGER PRIMARY KEY,blocks);""")
        for i, t in enumerate(["a cat story", "my car review", "pizza night"], 1):
            self.con.execute("INSERT INTO items(id,title,summary,snippet,tags,published) VALUES(?,?,?,?,?,?)", (i, t, "", "", "[]", int(time.time()) - i * 60))
        p = mock.patch.object(semantic._worker, "embed", side_effect=fake_embed)
        p.start()
        self.addCleanup(p.stop)

    def test_index_then_rank_finds_by_meaning_and_respects_candidates(self):
        self.assertEqual(semantic.index_new(self.con), 3)
        self.assertEqual(semantic.index_new(self.con), 0)   # unchanged: nothing to redo
        self.assertEqual(semantic.rank(self.con, "cat", [1, 2, 3])[0][0], 1)
        self.assertEqual([i for i, _ in semantic.rank(self.con, "cat", [2, 3])], [])   # candidates filter applies; weak matches are dropped

    def test_notes_change_the_vector_and_deleted_items_are_pruned(self):
        semantic.index_new(self.con)
        self.con.execute("INSERT INTO notes VALUES(1,3,'','remember the cat',1)")
        self.assertEqual(semantic.index_new(self.con), 1)   # item 3 now carries my note
        v = np.frombuffer(self.con.execute("SELECT vec FROM embeddings WHERE item_id=3").fetchone()[0], dtype=np.float32)
        self.assertGreater(v[AXES["cat"]], 0.5)   # the note's word is now part of the story's meaning
        self.con.execute("DELETE FROM items WHERE id=2")
        semantic.index_new(self.con)
        self.assertEqual(self.con.execute("SELECT count(*) FROM embeddings").fetchone()[0], 2)

    def test_old_vectors_are_dropped_unless_saved_noted_or_voted_on(self):
        old = int(time.time()) - 100 * 86400
        for i in (11, 12, 13, 14, 15):
            self.con.execute("INSERT INTO items(id,title,summary,snippet,tags,published) VALUES(?,?,?,?,?,?)", (i, f"cat old {i}", "", "", "[]", old))
        semantic.index_new(self.con)
        self.assertEqual(self.con.execute("SELECT count(*) FROM embeddings WHERE item_id>=11").fetchone()[0], 0)    # too old to be embedded at all
        self.con.execute("UPDATE items SET saved=1 WHERE id=12")
        self.con.execute("INSERT INTO notes VALUES(5,13,'','a note',1)")
        self.con.execute("INSERT INTO feedback VALUES(14, 1)")
        semantic.index_new(self.con)
        kept = sorted(r[0] for r in self.con.execute("SELECT item_id FROM embeddings WHERE item_id>=11"))
        self.assertEqual(kept, [12, 13, 14])                                       # saved, noted, voted: embedded and kept
        self.con.execute("UPDATE items SET saved=0 WHERE id=12")
        self.assertEqual(semantic.prune(self.con), 1)                              # no longer kept: pruned
        self.assertEqual(sorted(r[0] for r in self.con.execute("SELECT item_id FROM embeddings WHERE item_id>=11")), [13, 14])

    def test_recent_stories_are_rechecked_but_old_ones_are_not_rescanned(self):
        semantic.index_new(self.con)
        self.con.execute("UPDATE items SET summary='more about a cat' WHERE id=2")   # enrichment changed a recent story's text
        self.assertEqual(semantic.index_new(self.con), 1)
        self.con.execute("UPDATE items SET published=? WHERE id=2", (int(time.time()) - 20 * 86400,))
        self.con.execute("UPDATE items SET summary='changed again, cat' WHERE id=2")
        self.assertEqual(semantic.index_new(self.con), 0)                            # 20 days old: only missing vectors are filled in

    def test_empty_inputs(self):
        self.assertEqual(semantic.rank(self.con, "", [1]), [])
        self.assertEqual(semantic.rank(self.con, "cat", []), [])


if __name__ == "__main__":
    unittest.main()


class Similar(unittest.TestCase):
    def test_similar_skips_itself_copies_and_its_own_thread(self):
        con = sqlite3.connect(":memory:")
        con.executescript("CREATE TABLE items(id INTEGER PRIMARY KEY, published INT, group_id INT, thread_id INT);"
                          "CREATE TABLE embeddings(item_id INTEGER PRIMARY KEY, h TEXT, model TEXT, vec BLOB);")
        now = int(time.time())
        v = lambda *x: (np.array(x, dtype=np.float32) / np.linalg.norm(x)).tobytes()
        rows = [(1, now, None, 9, v(1, 0, 0)), (2, now, 1, 9, v(1, 0, 0)),          # 2 is a copy of 1
                (3, now, None, 9, v(1, 0.1, 0)),                                     # same thread as 1: on its Timeline already
                (4, now, None, None, v(1, 0.3, 0)), (5, now, None, None, v(0, 1, 0)),  # 4 close, 5 unrelated
                (6, now - 90 * 86400, None, None, v(1, 0, 0))]                       # too old
        for i, p, g, t, b in rows:
            con.execute("INSERT INTO items VALUES(?,?,?,?)", (i, p, g, t))
            con.execute("INSERT INTO embeddings VALUES(?,?,?,?)", (i, "h", "m", b))
        self.assertEqual([i for i, _ in semantic.similar(con, 1)], [4])
        self.assertEqual(semantic.similar(con, 99), [])
