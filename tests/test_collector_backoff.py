"""collector.py: a site that answers 429 is left alone for BACKOFF_S and shows as rate-limited (not failing); a good fetch clears it."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import collector
import db
import sourcehealth


class Backoff(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "sources.json").write_text(json.dumps({"feeds": [{"name": "r/x", "url": "https://r/x.rss", "kind": "community", "optional": True},
                                                                     {"name": "Blog", "url": "https://b/feed", "kind": "blog"}]}))
        ps = [mock.patch.object(db, "ROOT", self.tmp), mock.patch.object(db, "DB", self.tmp / "t.db"), mock.patch.object(db, "_ready", False),
              mock.patch("retire.retired_names", return_value=set())]
        for p in ps:
            p.start()
            self.addCleanup(p.stop)
        self.calls = []

    def run_once(self, now, answer):
        def fake(feed):
            self.calls.append(feed["name"])
            return (feed, [], answer) if feed["name"] == "r/x" else (feed, [], None)
        with mock.patch.object(collector, "fetch", side_effect=fake), mock.patch.object(collector.time, "time", return_value=now), \
                mock.patch.object(collector, "fetch_hn", return_value=[]), mock.patch.object(collector, "fetch_github", return_value=[]):
            try:
                collector.main()
            except SystemExit:
                pass

    def test_429_backs_off_then_recovers(self):
        self.run_once(1_000_000, "429 Client Error: Too Many Requests for url: https://r/x.rss")
        con = db.connect()
        r = con.execute("SELECT last_error, fails FROM sources WHERE name='r/x'").fetchone()
        self.assertTrue(r[0].startswith("rate-limited"))
        self.assertEqual(sourcehealth.verdict({"retired": 0, "last_error": r[0]})[0], "rate-limited")
        self.calls.clear()
        self.run_once(1_000_000 + 3600, None)                      # an hour later: not asked again
        self.assertEqual(self.calls, ["Blog"])
        self.calls.clear()
        self.run_once(1_000_000 + collector.BACKOFF_S + 60, None)  # after the back-off: asked, and the error clears
        self.assertIn("r/x", self.calls)
        self.assertEqual(db.connect().execute("SELECT last_error FROM sources WHERE name='r/x'").fetchone()[0], "")


if __name__ == "__main__":
    unittest.main()
