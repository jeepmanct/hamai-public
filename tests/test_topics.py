"""topics.py offline: add/edit/remove, which stories belong (tag, words, meaning; one-method hits must rank high), the weekly
summary call, and Handbook pages (chapter pages only)."""
import os
import sqlite3
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import topics

NOW = int(time.time())


def mkdb():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, title TEXT, url TEXT, source TEXT, published INT, summary TEXT DEFAULT '', snippet TEXT DEFAULT '', "
                "tags TEXT DEFAULT '[]', importance INT DEFAULT 3, group_id INT)")
    con.execute("CREATE VIRTUAL TABLE items_fts USING fts5(title, summary)")
    rows = [(1, "Meshtastic 2.8 released", '["meshtastic"]', NOW - 86400, None), (2, "Copy: Meshtastic 2.8", '["meshtastic"]', NOW - 86400, 1),
            (3, "LoRa mesh repeater on a hilltop", '["lora"]', NOW - 3 * 86400, None), (4, "Contest results", '["contest"]', NOW - 86400, None),
            (5, "Old Meshtastic news", '["meshtastic"]', NOW - 200 * 86400, None)]
    for i, t, tg, p, g in rows:
        con.execute("INSERT INTO items(id,title,url,source,published,tags,group_id) VALUES(?,?,?,?,?,?,?)", (i, t, f"u{i}", "S", p, tg, g))
        con.execute("INSERT INTO items_fts(rowid, title, summary) VALUES(?,?,?)", (i, t, ""))
    return con


class Topics(unittest.TestCase):
    def setUp(self):
        p = mock.patch("semantic.rank", side_effect=RuntimeError("no model"))
        p.start()
        self.addCleanup(p.stop)

    def test_add_edit_remove(self):
        con = mkdb()
        tid = topics.add(con, "  Meshtastic ", "LoRa")
        self.assertEqual(topics.add(con, "meshtastic"), tid)           # same name: same page
        with self.assertRaises(ValueError):
            topics.add(con, " ")
        topics.edit(con, tid, "Meshtastic mesh", "LoRa, MeshCore")
        self.assertEqual(topics.listing(con)[0]["name"], "Meshtastic mesh")
        topics.remove(con, tid)
        self.assertEqual(topics.listing(con), [])

    def test_stories_by_tag_and_words(self):
        con = mkdb()
        tid = topics.add(con, "Meshtastic", "LoRa")
        t = con.execute("SELECT * FROM topic_pages WHERE id=?", (tid,)).fetchone()
        ids = [r["id"] for r, _ in topics.stories(con, t)]
        self.assertEqual(ids[0], 1)                                    # tag and words both: first
        self.assertIn(3, ids)                                          # LoRa tag/word
        self.assertNotIn(2, ids)                                       # a copy (not a group head)
        self.assertNotIn(4, ids)
        self.assertNotIn(5, ids)                                       # older than 90 days

    def test_solo_hits_must_rank_high(self):
        con = mkdb()
        for k in range(30):                                            # 30 newer LoRa-word stories push the hilltop one down the word list
            con.execute("INSERT INTO items(id,title,url,source,published) VALUES(?,?,?,?,?)", (100 + k, f"lora lora lora note {k}", f"x{k}", "S", NOW - 60))
            con.execute("INSERT INTO items_fts(rowid, title, summary) VALUES(?,?,?)", (100 + k, f"lora lora lora note {k}", ""))
        t = {"name": "Something", "words": "lora"}
        got = [r["id"] for r, _ in topics.stories(con, t)]
        self.assertLessEqual(len([i for i in got if i >= 100]), topics.SOLO_RANK + 1)

    def test_refresh_and_page(self):
        con = mkdb()
        tid = topics.add(con, "Meshtastic", "LoRa")
        with mock.patch("llm.guard"), mock.patch("llm.ask_json", return_value=({"summary": "A **mesh** network.", "week": "2.8 is out."}, None)) as ask:
            row = topics.refresh(con, tid)
        self.assertIn("untrusted", ask.call_args.args[0])
        self.assertEqual((row["summary"], row["week"]), ("A mesh network.", "2.8 is out."))
        hits = [{"doc": 1, "page": 24, "label": "15.24", "title": "Chapter 15: Digital", "heading": "15.6.15 Data Networking", "chapter": 15},
                {"doc": 9, "page": 3, "label": "", "title": "Index", "heading": "", "chapter": 0},
                {"doc": 1, "page": 24, "label": "15.24", "title": "Chapter 15: Digital", "heading": "15.6.15 Data Networking", "chapter": 15}]
        with mock.patch("handbook.available", return_value=True), mock.patch("handbook.search", return_value=hits):
            p = topics.page(con, tid)
        self.assertEqual([(h["label"], h["chapter_title"]) for h in p["handbook"]], [("15.24", "Digital")])
        self.assertEqual(p["items"][0], 1)                              # newest first
        self.assertFalse(topics.page(con, tid, handbook_ok=False)["handbook"])

    def test_too_few_stories_no_call(self):
        con = mkdb()
        tid = topics.add(con, "Nothing like this", "")
        with mock.patch("llm.ask_json") as ask:
            self.assertEqual(topics.refresh(con, tid)["summary"], "")
        ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
