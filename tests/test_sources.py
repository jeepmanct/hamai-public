"""Source health page (/api/sources, public on share links). Run: cd ~/hamai && python3 -m unittest tests.test_sources -v"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db

_tmp = tempfile.TemporaryDirectory()
db.DB = Path(_tmp.name) / "test.db"
import app  # noqa: E402

NOW = int(time.time())


class Sources(unittest.TestCase):
    def setUp(self):
        db._ready = False
        db.DB.unlink(missing_ok=True)
        self.con = db.connect()

    def src(self, name, kind="news", ok=NOW - 60, err="", run=NOW - 60):
        self.con.execute("INSERT INTO sources(name,kind,last_run,last_ok,last_error) VALUES(?,?,?,?,?)", (name, kind, run, ok, err))

    def story(self, i, source, age_days=1, cat="business"):
        self.con.execute("INSERT INTO items(id,url,title,source,kind,published,fetched,summary,importance,enriched,tags,category) VALUES(?,?,?,?,?,?,?,?,3,2,'[]',?)",
                         (i, f"https://x/{i}", f"t{i}", source, "rss", NOW - age_days * 86400, NOW, "s", cat))

    def test_states_counts_and_no_leaks(self):
        self.src("Good")
        self.src("Quiet")
        self.src("Limited", ok=None, err="429 Client Error: Too Many Requests for url: https://www.reddit.com/secret?token=abc")
        self.src("Broken", ok=NOW - 9 * 86400, err="not well-formed (invalid token): line 26")
        self.src("Gone", run=NOW - 10 * 86400)                       # not run for days: no longer listed
        self.story(1, "Good")
        self.story(2, "Good", age_days=3)
        self.story(3, "Quiet", age_days=45)
        self.con.commit()
        d = app.api_sources()
        by = {s["name"]: s for s in d["sources"]}
        self.assertEqual(set(by), {"Good", "Quiet", "Limited", "Broken"})
        self.assertEqual((by["Good"]["state"], by["Good"]["n30"], by["Good"]["n7"]), ("working", 2, 2))
        self.assertEqual(by["Quiet"]["state"], "quiet")
        self.assertEqual((by["Limited"]["state"], by["Limited"]["why"]), ("down", "rate-limited by the site"))
        self.assertEqual(by["Broken"]["why"], "feed is broken")
        self.assertEqual((d["total"], d["working"], d["quiet"], d["down"]), (4, 1, 1, 2))
        blob = json.dumps(d)
        for secret in ("token=abc", "reddit.com/secret", "Too Many Requests", "last_error", "line 26"):
            self.assertNotIn(secret, blob)

    def test_topics_flag_thin_ones(self):
        self.src("A")
        for i in range(50):
            self.story(i, "A", cat="agents")
        self.story(900, "A", cat="pricing")
        self.con.commit()
        t = {x["category"]: x for x in app.api_sources()["topics"]}
        self.assertTrue(t["pricing"]["thin"])
        self.assertTrue(t["agents"]["thin"])         # 50 stories but one source: still thin

    def test_is_public_on_share_links(self):
        import share
        self.assertIn("sources", share.PUBLIC_API)
        self.assertIn("sources", share.TAB_NAMES)
        self.assertTrue(share.link_allows({"tabs": ["sources"]}, "sources"))
        self.assertFalse(share.link_allows({"tabs": ["news"]}, "sources"))


if __name__ == "__main__":
    unittest.main()
