import sqlite3
import unittest

import enrich
import gold


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT, source TEXT, url TEXT, published INTEGER, summary TEXT,
        snippet TEXT, kind TEXT, importance INTEGER, enriched INTEGER, group_id INTEGER, category TEXT);""")
    import time
    now = int(time.time())
    for i in range(1, 121):
        imp = 1 + (i % 5)
        con.execute("INSERT INTO items VALUES(?,?,?,?,?,?,?,?,?,2,NULL,?)", (i, f"t{i}", "S", f"https://x.example/{i}", now - 3600, "sum", "x" * (50 if i % 2 else 300), "news", imp, f"c{i % 4}"))
    return con


class Gold(unittest.TestCase):
    def test_sample_is_stratified_fixed_and_hides_the_model_score(self):
        con = mem()
        gold.build(con)
        n = con.execute("SELECT count(*) FROM gold").fetchone()[0]
        self.assertEqual(n, 50)
        gold.build(con)   # idempotent: the sample never changes once drawn
        self.assertEqual(con.execute("SELECT count(*) FROM gold").fetchone()[0], 50)
        self.assertTrue(all("haiku" not in i and "importance" not in i for i in gold.items(con)))

    def test_labels_and_agreement(self):
        con = mem()
        gold.build(con)
        rows = con.execute("SELECT item_id, haiku FROM gold LIMIT 6").fetchall()
        for r in rows[:4]:
            gold.set_label(con, r["item_id"], r["haiku"])            # same as the scorer
        gold.set_label(con, rows[4]["item_id"], 5 if rows[4]["haiku"] < 4 else 1)   # far off
        gold.set_label(con, rows[5]["item_id"], gold.SKIP)
        s = gold.stats(con)
        self.assertEqual((s["rated"], s["skipped"], s["answered"]), (5, 1, 6))
        self.assertEqual(s["all"]["exact"], 80)

    def test_bad_labels_are_refused(self):
        con = mem()
        gold.build(con)
        with self.assertRaises(ValueError):
            gold.set_label(con, 1, 9)
        with self.assertRaises(ValueError):
            gold.set_label(con, 99999, 3)


class Extend(unittest.TestCase):
    def test_second_round_adds_only_new_stories(self):
        con = mem()
        gold.build(con)
        first = {r[0] for r in con.execute("SELECT item_id FROM gold")}
        added = gold.extend(con, seed=1)
        second = {r[0] for r in con.execute("SELECT item_id FROM gold")} - first
        self.assertEqual(len(second), added)
        self.assertGreater(added, 20)
        self.assertEqual(first & second, set())

    def test_stories_from_an_already_sampled_group_are_skipped(self):
        con = mem()
        gold.build(con)
        sampled = con.execute("SELECT item_id FROM gold LIMIT 1").fetchone()[0]
        other = con.execute("SELECT id FROM items WHERE id NOT IN (SELECT item_id FROM gold) LIMIT 1").fetchone()[0]
        con.execute("UPDATE items SET group_id=? WHERE id IN (?, ?)", (sampled, sampled, other))   # same story as one already sampled
        gold.extend(con, seed=2)
        self.assertIsNone(con.execute("SELECT 1 FROM gold WHERE item_id=?", (other,)).fetchone())


class Prompt(unittest.TestCase):
    def test_article_text_is_added_only_where_given(self):
        batch = [{"id": 1, "title": "A", "source": "S", "snippet": "snip"}, {"id": 2, "title": "B", "source": "S", "snippet": ""}]
        p = enrich.build_prompt(batch, {2: "opening text"})
        self.assertIn("[0] A\nSource: S\nSnippet: snip\n\n[1] B", p)   # story 0 has no article line
        self.assertEqual(p.count("Article start:"), 1)
        self.assertTrue(p.rstrip().endswith("Article start: opening text"))
        self.assertEqual(enrich.build_prompt(batch), enrich.build_prompt(batch, {}))

    def test_no_fetch_for_long_snippets_or_blocked_hosts(self):
        self.assertEqual(enrich.lead_text({"snippet": "x" * 300, "kind": "news", "url": "https://a.example/x"}), "")
        self.assertEqual(enrich.lead_text({"snippet": "", "kind": "news", "url": "https://news.google.com/rss/articles/x"}), "")
        self.assertEqual(enrich.lead_text({"snippet": "", "kind": "video", "url": "https://a.example/x"}), "")



class RateAny(unittest.TestCase):
    def test_rate_story_outside_sample_is_kept_out_of_stats(self):
        con = mem()
        gold.build(con)
        before = gold.stats(con)
        outside = next(r[0] for r in con.execute("SELECT id FROM items WHERE id NOT IN (SELECT item_id FROM gold)"))
        gold.rate_story(con, outside, 5)
        self.assertEqual(con.execute("SELECT score, pick FROM gold WHERE item_id=?", (outside,)).fetchone()[:], (5, "own"))
        self.assertEqual(gold.stats(con), before)                     # a story you picked is not a random sample
        self.assertEqual(gold.labels(con, [outside, 999]), {outside: 5})
        gold.rate_story(con, outside, 2)                              # changing your mind updates the same row
        self.assertEqual(gold.labels(con, [outside]), {outside: 2})
        inside = con.execute("SELECT item_id FROM gold WHERE pick IS NULL LIMIT 1").fetchone()[0]
        gold.rate_story(con, inside, 4)                               # a sampled story keeps its random-sample status
        self.assertIsNone(con.execute("SELECT pick FROM gold WHERE item_id=?", (inside,)).fetchone()[0])
        with self.assertRaises(ValueError):
            gold.rate_story(con, outside, 9)
        with self.assertRaises(ValueError):
            gold.rate_story(con, 12345, 3)

if __name__ == "__main__":
    unittest.main()
