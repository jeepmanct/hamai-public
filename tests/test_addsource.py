import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import addsource
import db


class AddSource(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "sources.json").write_text(json.dumps({"feeds": [{"name": "Old", "url": "https://old.example/feed", "kind": "blog"}]}))
        self.dbpath = self.tmp / "t.db"
        con = sqlite3.connect(self.dbpath)
        con.executescript("""CREATE TABLE items(id INTEGER PRIMARY KEY,url TEXT UNIQUE,title,source,kind,published,fetched,snippet DEFAULT '');
            CREATE TABLE sources(name TEXT PRIMARY KEY,kind,last_run,last_ok,last_error DEFAULT '',last_count,last_new,fails DEFAULT 0,tune,tune_lock);""")
        con.commit(); con.close()
        now = int(time.time())
        iso = lambda t: time.strftime("%a, %d %b %Y %H:%M:%S +0000", time.gmtime(t))
        self.entries = [("New HF transceiver released", "https://new.example/a", iso(now - 3600), "about a ham radio rig"),
                        ("Cake recipe", "https://new.example/b", iso(now - 7200), "flour")]
        self.patches = [mock.patch.object(db, "ROOT", self.tmp), mock.patch.object(db, "connect", lambda: self._con()),
                        mock.patch.object(addsource, "locate", lambda u: ("New Blog", "https://new.example/feed", self.entries)),
                        mock.patch.object(addsource, "judge", lambda *a: {"score": 7, "blurb": "ok", "kind": "blog"})]
        for p in self.patches:
            p.start()

    def _con(self):
        c = sqlite3.connect(self.dbpath); c.row_factory = sqlite3.Row; return c

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_scan_flags_ai_and_writes_nothing(self):
        r = addsource.scan("new.example")
        self.assertEqual((r["total"], r["ai"]), (2, 1))
        self.assertTrue(r["articles"][0]["ai"] or r["articles"][1]["ai"])
        self.assertEqual(len(json.load(open(self.tmp / "sources.json"))["feeds"]), 1)
        self.assertEqual(self._con().execute("SELECT count(*) FROM items").fetchone()[0], 0)

    def test_commit_keeps_source_and_stores_picks(self):
        r = addsource.scan("new.example")
        ai = [i for i, a in enumerate(r["articles"]) if a["ai"]]
        out = addsource.commit(r["id"], "New Blog", "news", True, True, ai)
        self.assertEqual(out["articles"], 1)
        feeds = json.load(open(self.tmp / "sources.json"))["feeds"]
        self.assertEqual(feeds[-1], {"name": "New Blog", "url": "https://new.example/feed", "kind": "news", "ai_only": True})
        self.assertEqual(self._con().execute("SELECT source, kind FROM items").fetchone()[:], ("New Blog", "news"))
        with self.assertRaises(ValueError):   # scan is single-use
            addsource.commit(r["id"], "New Blog")

    def test_duplicate_source_refused_but_articles_ok(self):
        r = addsource.scan("new.example")
        addsource.commit(r["id"], "Old", "blog", False, False, [0])      # not keeping: just articles
        r = addsource.scan("new.example")
        with self.assertRaises(ValueError):
            addsource.commit(r["id"], "Old", "blog", False, True, [])    # name clash with a configured source


if __name__ == "__main__":
    unittest.main()
