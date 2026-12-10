import json
import sqlite3
import time
import unittest

import audience

NOW = 2_000_000_000
DAY = time.strftime("%Y-%m-%d", time.localtime(NOW - 86400))


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""CREATE TABLE items (id INTEGER PRIMARY KEY, category TEXT, tags TEXT DEFAULT '[]', published INTEGER, enriched INTEGER DEFAULT 2);
        CREATE TABLE clicks (item_id INTEGER NOT NULL, day TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (item_id, day));""")
    for i in range(1, 41):
        con.execute("INSERT INTO items(id, category, tags, published) VALUES(?,?,?,?)", (i, "agents" if i <= 10 else "policy", json.dumps(["mcp"] if i <= 10 else ["law"]), NOW - 3600))
    return con


class Audience(unittest.TestCase):
    def test_too_few_opens_says_nothing(self):
        con = mem()
        con.execute("INSERT INTO clicks VALUES(1, ?, 4)", (DAY,))
        r = audience.interest(con, now=NOW)
        self.assertEqual((r["opens"], r["categories"], r["tags"]), (4, [], []))

    def test_lift_is_share_of_opens_over_share_of_stories(self):
        con = mem()
        for i in (1, 2, 3):
            con.execute("INSERT INTO clicks VALUES(?, ?, 2)", (i, DAY))        # 6 opens on 3 'agents' stories (10 of 40 stories = 25%)
        r = audience.interest(con, now=NOW)
        self.assertEqual(len(r["categories"]), 1)
        c = r["categories"][0]
        self.assertEqual((c["name"], c["opens"], c["stories"], c["lift"]), ("agents", 6, 3, 4.0))   # 100% of opens / 25% of stories
        self.assertEqual(r["tags"][0]["name"], "mcp")

    def test_one_story_with_many_opens_is_not_a_trend(self):
        con = mem()
        con.execute("INSERT INTO clicks VALUES(1, ?, 50)", (DAY,))
        self.assertEqual(audience.interest(con, now=NOW)["categories"], [])   # 50 opens but only 1 story (needs 3)

    def test_old_clicks_age_out(self):
        con = mem()
        for i in (1, 2, 3):
            con.execute("INSERT INTO clicks VALUES(?, '2000-01-01', 9)", (i,))
        self.assertEqual(audience.interest(con, now=NOW)["opens"], 0)

    def test_output_carries_no_identity(self):
        con = mem()
        for i in (1, 2, 3):
            con.execute("INSERT INTO clicks VALUES(?, ?, 2)", (i, DAY))
        flat = json.dumps(audience.interest(con, now=NOW))
        for word in ("ip", "link", "token", "email", "reader"):
            self.assertNotIn(f'"{word}"', flat)


if __name__ == "__main__":
    unittest.main()
