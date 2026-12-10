"""Reading mode + highlights tests. Run: cd ~/hamai && python3 -m unittest tests.test_notes -v
Throwaway database, no network."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db

_tmp = tempfile.TemporaryDirectory()
db.DB = Path(_tmp.name) / "test.db"
import notes  # noqa: E402

PARA = "This is a reasonably long paragraph about language models and how they are trained on very large datasets. " * 3
PAGE = f"""<html><head><meta name="author" content="Ada Writer"></head><body>
<nav><a href="/">Home</a><a href="/x">Products</a></nav>
<div class="sidebar"><p>Subscribe to our newsletter for updates and more things you may want</p></div>
<article><h1>Big news</h1><p>{PARA} one</p><h2>Details</h2><p>{PARA} 🎉 emoji ahead</p>
<ul><li>First point that is long enough</li><li><a href="/a">nav link</a></li></ul>
<blockquote><p>A quoted sentence that is long enough to keep around.</p></blockquote>
<p>Share this</p><p>{PARA} two</p></article><footer><p>Copyright someone</p></footer></body></html>"""


def item(con, i=1, kind="rss"):
    con.execute("INSERT INTO items(id,title,url,source,published,kind,fetched) VALUES(?,?,?,?,?,?,?)",
                (i, "Story %d" % i, "https://example.com/%d" % i, "Example", int(time.time()), kind, int(time.time())))
    con.commit()


class T(unittest.TestCase):
    def setUp(self):
        self.con = db.connect()
        for t in ("notes", "articles", "items"):
            self.con.execute("DELETE FROM " + t)
        item(self.con)

    def test_extract(self):
        d = notes.extract(PAGE)
        kinds = [b[0] for b in d["blocks"]]
        text = " ".join(b[1] for b in d["blocks"])
        self.assertEqual(d["author"], "Ada Writer")
        self.assertIn("h", kinds)
        self.assertIn("q", kinds)
        self.assertIn("li", kinds)
        self.assertNotIn("Subscribe", text)
        self.assertNotIn("Share this", text)
        self.assertNotIn("Copyright", text)
        d2 = notes.extract(PAGE.replace("</article>", "<h2>Top Stories</h2><p>" + PARA + " junk</p><h2>Last</h2></article>"))
        self.assertNotIn("junk", " ".join(b[1] for b in d2["blocks"]))
        self.assertNotEqual(d2["blocks"][-1][0], "h")
        self.assertNotIn("nav link", text)
        self.assertGreater(d["words"], 150)

    def test_article_caches_and_falls_back(self):
        with mock.patch("discover.safe_get", return_value=(PAGE, "u")) as g:
            a = notes.article(self.con, 1)
            b = notes.article(self.con, 1)
        self.assertTrue(a["ok"] and b["ok"])
        self.assertEqual(g.call_count, 1)
        item(self.con, 2)
        with mock.patch("discover.safe_get", return_value=("<html><body><p>tiny</p></body></html>", "u")):
            self.assertFalse(notes.article(self.con, 2)["ok"])
        with mock.patch("discover.safe_get", side_effect=ValueError("blocked url")):
            item(self.con, 3)
            self.assertFalse(notes.article(self.con, 3)["ok"])
        item(self.con, 4, kind="video")
        self.assertIn("video", notes.article(self.con, 4)["reason"])

    def _art(self):
        with mock.patch("discover.safe_get", return_value=(PAGE, "u")):
            return notes.article(self.con, 1)

    def test_highlight_anchor_checked(self):
        a = self._art()
        bi = next(i for i, b in enumerate(a["blocks"]) if "emoji" in b[1])
        txt = a["blocks"][bi][1]
        s = len(txt[:txt.index("🎉")].encode("utf-16-le")) // 2     # UTF-16 offset, as the browser reports it
        h = notes.add(self.con, {"item_id": 1, "block": bi, "start": s, "end": s + 2 + 6, "color": "green"})
        self.assertEqual(h["quote"], "🎉 emoji")
        with self.assertRaises(ValueError):
            notes.add(self.con, {"item_id": 1, "block": bi, "start": s + 3, "end": s + 9})    # overlap
        with self.assertRaises(ValueError):
            notes.add(self.con, {"item_id": 1, "block": 999, "start": 0, "end": 5})
        with self.assertRaises(ValueError):
            notes.add(self.con, {"item_id": 1, "block": bi, "start": 5, "end": 5})
        with self.assertRaises(ValueError):
            notes.add(self.con, {"item_id": 99, "block": -1, "note": "x"})

    def test_story_note_update_delete_list_export(self):
        a = self._art()
        n = notes.add(self.con, {"item_id": 1, "block": -1, "note": "Remember <this>"})
        with self.assertRaises(ValueError):
            notes.add(self.con, {"item_id": 1, "block": -1, "note": "second"})
        notes.add(self.con, {"item_id": 1, "block": 0, "start": 0, "end": 3, "color": "nope", "note": "why"})
        self.assertEqual(notes.for_item(self.con, 1)[0]["block"], -1)
        u = notes.update(self.con, n["id"], {"note": "Edited", "color": "blue"})
        self.assertEqual((u["note"], u["color"]), ("Edited", "blue"))
        with self.assertRaises(ValueError):
            notes.update(self.con, n["id"], {"note": "  "})
        self.assertEqual(len(notes.listing(self.con, "edited")["groups"][0]["notes"]), 1)
        self.assertEqual(notes.listing(self.con, "100%")["groups"], [])      # LIKE wildcards are escaped
        md = notes.export_md(self.con)
        self.assertIn("## [Story 1](https://example.com/1)", md)
        self.assertIn("**Note:** Edited", md)
        notes.delete(self.con, n["id"])
        self.assertEqual(notes.listing(self.con)["total"], 1)

    def test_widget_small(self):
        top = [{"id": 1, "title": "T" * 300, "source": "S", "published": int(time.time()) - 60, "importance": 4}]
        w = notes.widget(self.con, top, {"new": 5, "new_top": 2, "later": 1}, [{"provider": "OpenAI"}])
        self.assertEqual(len(w["top"][0]["title"]), 140)
        self.assertEqual((w["new"], w["issues"]), (5, ["OpenAI"]))
        self.assertLess(len(json.dumps(w)), 2000)


if __name__ == "__main__":
    unittest.main()
