import sqlite3
import time
import unittest

import numpy as np

import dedupe

NOW = int(time.time())


def unit(*v):
    a = np.array(v, dtype=np.float32)
    return a / np.linalg.norm(a)


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT, source TEXT, importance INTEGER DEFAULT 3, published INTEGER, enriched INTEGER DEFAULT 2, group_id INTEGER)")
    return con


def add(con, i, source="S", imp=3, age_h=48, group=None):
    con.execute("INSERT INTO items(id,title,source,importance,published,group_id) VALUES(?,?,?,?,?,?)", (i, f"headline {i}", source, imp, NOW - age_h * 3600, group))


class EmbedPass(unittest.TestCase):
    def setUp(self):
        self.con = mem()
        # 1,2,3 are one story; 4,5 another; 6 is alone; 7 is similar-ish to 1 but a different event
        self.vec = {1: unit(1, 0, 0), 2: unit(1, .05, 0), 3: unit(1, 0, .06), 4: unit(0, 1, 0), 5: unit(0, 1, .04), 6: unit(0, 0, 1), 7: unit(.93, .1, .35)}
        for i, h in zip(range(1, 8), (60, 50, 40, 30, 20, 10, 55)):
            add(self.con, i, f"Out{i}", imp=5 - i % 3, age_h=h)

    def test_candidates_are_close_vectors_and_capped(self):
        cl = dedupe.candidate_clusters(self.con, NOW, vectors=self.vec)
        sets = [sorted(c) for c in cl]
        self.assertIn([1, 2, 3, 7], sets)        # 7 is only similar-ish: it is a candidate, and the model decides
        self.assertIn([4, 5], sets)
        self.assertFalse(any(6 in c for c in cl))
        big = {i: unit(1, i * 1e-3, 0) for i in range(100, 130)}
        for i in big:
            add(self.con, i)
        self.assertTrue(all(len(c) <= dedupe.CLUSTER_MAX for c in dedupe.candidate_clusters(self.con, NOW, vectors=big)))

    def test_only_confirmed_groups_inside_a_cluster_are_merged_and_remembered(self):
        asks = []

        def fake(s, u):
            asks.append(u)
            return {"groups": [[1, 2], [4, 5], [1, 4], [999, 2]]}     # [1,4] spans two clusters and 999 does not exist: both ignored
        n = dedupe.embed_pass(self.con, NOW, ask_json=fake, vectors=self.vec)
        g = {r["id"]: r["group_id"] for r in self.con.execute("SELECT id, group_id FROM items")}
        self.assertEqual(n, 2)
        self.assertEqual((g[1], g[2]), (g[1], g[1]))                  # 1 and 2 share a head (the higher-rated one)
        self.assertEqual(g[4], g[5])
        self.assertIsNone(g[3])                                       # the model did not confirm 3 with them
        self.assertIsNone(g[6])
        self.assertEqual(len(asks), 1)
        self.assertEqual(dedupe.embed_pass(self.con, NOW, ask_json=fake, vectors=self.vec), 0)     # judged clusters are not asked about again
        self.assertEqual(len(asks), 1)

    def test_head_is_highest_rated_and_old_group_members_follow(self):
        self.con.execute("UPDATE items SET group_id=3 WHERE id IN (3)")   # 3 heads a group; pretend 6 is its member
        self.con.execute("UPDATE items SET group_id=3 WHERE id=6")
        self.con.execute("UPDATE items SET importance=1 WHERE id=3")
        self.con.execute("UPDATE items SET importance=5 WHERE id=2")
        dedupe.embed_pass(self.con, NOW, ask_json=lambda s, u: {"groups": [[2, 3]]}, vectors=self.vec)
        g = {r["id"]: r["group_id"] for r in self.con.execute("SELECT id, group_id FROM items")}
        self.assertEqual((g[2], g[3], g[6]), (2, 2, 2))               # 3's whole group moved under 2

    def test_failed_call_is_retried_and_restore_survives_the_haiku_reset(self):
        def boom(s, u):
            raise RuntimeError("down")
        self.assertEqual(dedupe.embed_pass(self.con, NOW, ask_json=boom, vectors=self.vec), 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM dedupe_checked").fetchone()[0], 0)
        dedupe.embed_pass(self.con, NOW, ask_json=lambda s, u: {"groups": [[4, 5]]}, vectors=self.vec)
        head = self.con.execute("SELECT group_id FROM items WHERE id=5").fetchone()[0]
        self.con.execute("UPDATE items SET group_id=NULL")            # what first_pass does to the newest stories each run
        self.assertGreater(dedupe.restore_verified(self.con), 0)
        self.assertEqual(self.con.execute("SELECT group_id FROM items WHERE id=5").fetchone()[0], head)

    def test_restore_flattens_chains(self):
        dedupe.embed_pass(self.con, NOW, ask_json=lambda s, u: {"groups": [[4, 5]]}, vectors=self.vec)
        head = self.con.execute("SELECT group_id FROM items WHERE id=5").fetchone()[0]
        other = 6
        self.con.execute("UPDATE items SET group_id=NULL")
        self.con.execute("UPDATE items SET group_id=? WHERE id=?", (other, head))   # haiku regrouped the old head under 6
        dedupe.restore_verified(self.con)
        member = 5 if head == 4 else 4
        self.assertEqual(self.con.execute("SELECT group_id FROM items WHERE id=?", (member,)).fetchone()[0], other)


if __name__ == "__main__":
    unittest.main()


class TitlePassAndRecheck(unittest.TestCase):
    def setUp(self):
        self.con = mem()
        self.con.execute("UPDATE items SET title=title")

    def _add(self, i, title, imp=3, age_h=10):
        self.con.execute("INSERT INTO items(id,title,source,importance,published) VALUES(?,?,?,?,?)", (i, title, f"Out{i}", imp, NOW - age_h * 3600))

    def test_title_pass_merges_same_words_and_numbers_only(self):
        self._add(1, "TSMC to invest up to $1 billion in Anthropic, OpenAI")
        self._add(2, "TSMC to invest up to USD 1 billion in Anthropic, OpenAI", imp=4)
        self._add(3, "OpenAI raises $11B at a $1.25T valuation")
        self._add(4, "OpenAI raises $9B at a $1.25T valuation")      # same words, different number: never merged
        self._add(5, "Something unrelated entirely")
        v = {1: unit(1, 0, 0), 2: unit(1, .01, 0), 3: unit(0, 1, 0), 4: unit(0, 1, .01), 5: unit(0, 0, 1)}
        self.assertEqual(dedupe.title_pass(self.con, NOW, vectors=v), 1)
        g = {r["id"]: r["group_id"] for r in self.con.execute("SELECT id, group_id FROM items")}
        self.assertEqual((g[1], g[2]), (2, 2))                          # the higher-rated copy heads the group
        self.assertIsNone(g[3])
        self.assertIsNone(g[4])
        self.assertEqual(self.con.execute("SELECT count(*) FROM dedupe_verified").fetchone()[0], 2)   # kept across first_pass resets

    def test_old_no_verdicts_are_asked_again(self):
        for i in (1, 2):
            self._add(i, f"headline {i}")
        v = {1: unit(1, 0, 0), 2: unit(1, .02, 0)}
        asks = []
        dedupe.embed_pass(self.con, NOW, ask_json=lambda s, u: asks.append(u) or {"groups": []}, vectors=v)
        dedupe.embed_pass(self.con, NOW + 3600, ask_json=lambda s, u: asks.append(u) or {"groups": []}, vectors=v)
        self.assertEqual(len(asks), 1)
        dedupe.embed_pass(self.con, NOW + (dedupe.RECHECK_HOURS + 1) * 3600, ask_json=lambda s, u: asks.append(u) or {"groups": [[1, 2]]}, vectors=v)
        self.assertEqual(len(asks), 2)


class SameSource(unittest.TestCase):
    def test_replies_and_repeats_merge_weekly_posts_do_not(self):
        import sqlite3
        import time as _t
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT, source TEXT, importance INTEGER DEFAULT 3, published INTEGER, enriched INTEGER DEFAULT 2, group_id INTEGER)")
        now = int(_t.time())
        rows = [(1, "Re: [afreet] DX Atlas Pro v.1.0", "DXLab", now - 9000), (2, "[afreet] DX Atlas Pro v.1.0", "DXLab", now - 10000),
                (3, "RE: Re: [afreet] DX Atlas Pro v.1.0", "DXLab", now - 3000),
                (4, "DX Atlas Pro v.1.0", "Other list", now - 3000),                                  # another source: left to the other passes
                (5, "The ARRL Solar Update", "ARRL News", now - 4 * 86400), (6, "The ARRL Solar Update", "ARRL News", now - 600),   # weekly
                (7, "Re: short", "DXLab", now - 100), (8, "Re: short", "DXLab", now - 50)]                 # subject too short to trust
        con.executemany("INSERT INTO items(id,title,source,published) VALUES(?,?,?,?)", rows)
        self.assertEqual(dedupe.same_source_pass(con, now), 2)
        g = {r["id"]: r["group_id"] for r in con.execute("SELECT id, group_id FROM items")}
        self.assertEqual((g[1], g[2], g[3]), (2, 2, 2))              # the starter (no Re:) heads the conversation
        self.assertEqual((g[4], g[5], g[6], g[7]), (None, None, None, None))
        self.assertEqual(dedupe.same_source_pass(con, now), 0)
