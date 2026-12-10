import sqlite3
import unittest

import leadtime

NOW = 2_000_000_000
H = 3600


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""CREATE TABLE items (id INTEGER PRIMARY KEY, source TEXT, published INTEGER, importance INTEGER, group_id INTEGER, saved INTEGER DEFAULT 0, read INTEGER DEFAULT 0);
        CREATE TABLE sources (name TEXT PRIMARY KEY, kind TEXT, tune TEXT DEFAULT '', tune_lock INTEGER DEFAULT 0);
        CREATE TABLE feedback (item_id INTEGER, vote INTEGER, ts INTEGER);""")
    for n, k in (("Original", "blog"), ("Copycat", "news"), ("Lab", "lab"), ("Solo", "news")):
        con.execute("INSERT INTO sources(name, kind) VALUES(?,?)", (n, k))
    return con


def story_group(con, gid, specs):
    """specs = [(source, hours after the first, importance)]; the first spec is the group's primary item."""
    for n, (src, lag, imp) in enumerate(specs):
        con.execute("INSERT INTO items(id, source, published, importance, group_id) VALUES(?,?,?,?,?)",
                    (gid + n, src, NOW - 20 * 86400 + int(lag * H), imp, None if n == 0 else gid))


class LeadTime(unittest.TestCase):
    def world(self, n=14, copycat_imp=2, original_imp=3):
        con = mem()
        for g in range(n):
            story_group(con, 1000 + g * 10, [("Original", 0, original_imp), ("Copycat", 9, copycat_imp)])
        return con

    def test_firsts_lags_and_copies(self):
        con = self.world()
        st = leadtime.compute(con, NOW)
        self.assertEqual((st["Original"]["groups"], st["Original"]["firsts"]), (14, 14))
        self.assertEqual((st["Copycat"]["firsts"], round(st["Copycat"]["lag"])), (0, 9))
        self.assertEqual(st["Copycat"]["copies"], 1.0)
        self.assertEqual(st["Copycat"]["unique"], 0)

    def test_joint_first_counts_as_first(self):
        con = mem()
        story_group(con, 1, [("Original", 0, 3), ("Copycat", 0.25, 3)])
        st = leadtime.compute(con, NOW)
        self.assertEqual((st["Original"]["firsts"], st["Copycat"]["firsts"]), (1, 1))

    def test_copycat_is_muted_only_with_apply(self):
        con = self.world()
        res = leadtime.run(con, now=NOW)
        self.assertEqual([r[0] for r in res["redundant"]], ["Copycat"])
        self.assertEqual(con.execute("SELECT tune FROM sources WHERE name='Copycat'").fetchone()[0], "")
        leadtime.run(con, apply=True, now=NOW)
        self.assertEqual(con.execute("SELECT tune FROM sources WHERE name='Copycat'").fetchone()[0], "muted")
        self.assertEqual(con.execute("SELECT tune FROM sources WHERE name='Original'").fetchone()[0], "")

    def test_protections(self):
        con = self.world(n=11)                                                   # too few shared stories to judge
        self.assertEqual(leadtime.run(con, now=NOW)["redundant"], [])
        con = self.world()
        con.execute("UPDATE items SET importance=4 WHERE source='Copycat' AND id=1001")   # one big story of its own... but it is in a group
        self.assertEqual([r[0] for r in leadtime.run(con, now=NOW)["redundant"]], ["Copycat"])   # group member, not an 'own' story
        con.execute("INSERT INTO items(id, source, published, importance, group_id) VALUES(5000,'Copycat',?,5,NULL)", (NOW - 86400,))
        self.assertEqual(leadtime.run(con, now=NOW)["redundant"], [])             # a 5-star story only it had
        for setup in ("UPDATE sources SET tune_lock=1 WHERE name='Copycat'", "UPDATE sources SET kind='lab' WHERE name='Copycat'", "UPDATE items SET saved=1 WHERE id=1001"):
            c = self.world()
            c.execute(setup)
            self.assertEqual(leadtime.run(c, now=NOW)["redundant"], [], setup)
        c = self.world()
        c.execute("INSERT INTO feedback VALUES(1001, 1, 1)")
        self.assertEqual(leadtime.run(c, now=NOW)["redundant"], [])                # you liked one of its stories

    def test_scoops(self):
        con = mem()
        for g in range(4):
            story_group(con, 100 + g * 10, [("Original", 0, 5), ("Copycat", 3, 4)])
        res = leadtime.run(con, now=NOW)
        self.assertEqual(res["scoops"], [("Original", 4)])


if __name__ == "__main__":
    unittest.main()
