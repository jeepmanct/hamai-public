"""A share link reaches the Handbook only when you turned it on for that link, never gets the PDF files, and Ask on that link
gets Handbook excerpts while other links' Ask does not. Runs the real share server on a free port with throwaway link files."""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import app
import handbook
import share


class ShareHandbook(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.p = [mock.patch.object(share, n, self.tmp / (n.lower() + ".json")) for n in ("LINKS_FILE", "VISITS_FILE", "SUBS_FILE", "STATE_FILE")]
        self.p.append(mock.patch.object(share, "log_access", lambda *a, **k: None))
        import watch
        self.p.append(mock.patch.object(watch, "notify", lambda *a, **k: None))   # a first visit would push "X opened their link"
        for x in self.p:
            x.start()
        share.add_link("Closed")
        share.add_link("Opened")
        ls = share.links()
        self.closed, self.opened = ls[0], ls[1]
        share.set_handbook(self.opened["id"], True)
        self.opened = share.links()[1]
        share._handlers.update(app.SHARE_API)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), share.H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}/hub/s/"

    def tearDown(self):
        self.srv.shutdown()
        for x in self.p:
            x.stop()

    def get(self, link, path):
        try:
            r = urllib.request.urlopen(self.base + link["token"] + path, timeout=10)
            return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, b""

    def test_gate(self):
        fake = {"available": True}
        with mock.patch.object(handbook, "available", return_value=True), mock.patch.object(handbook, "stats", return_value={"docs": 1}), \
                mock.patch.object(handbook, "search", return_value=[]), mock.patch.object(handbook, "page", return_value={"text": "p"}), \
                mock.patch.object(handbook, "page_image", return_value=b"\x89PNGfake"):
            self.assertEqual(self.get(self.closed, "/api/handbook?q=swr")[0], 404)
            self.assertEqual(self.get(self.closed, "/api/handbook/img?doc=1&page=1")[0], 404)
            code, body = self.get(self.opened, "/api/handbook?q=swr")
            self.assertEqual((code, json.loads(body)["shared"]), (200, True))
            self.assertEqual(self.get(self.opened, "/api/handbook/img?doc=1&page=1"), (200, b"\x89PNGfake"))
            self.assertEqual(self.get(self.opened, "/api/handbook/page?doc=1&page=1")[0], 200)
            self.assertEqual(self.get(self.opened, "/api/handbook/file?doc=1")[0], 404)    # never the PDF files
        self.assertIn(b"window.__HB=true", self.get(self.opened, "/")[1])
        self.assertIn(b"window.__HB=false", self.get(self.closed, "/")[1])

    def test_predictions_read_only_and_daily_gated(self):
        import predictions
        with mock.patch.object(predictions, "listing", return_value={"open": [], "review": [{"claim": "x"}], "review_left": 3, "counts": {}}):
            app._cache.pop("predictions:pub", None)
            code, body = self.get(self.closed, "/api/predictions")
        d = json.loads(body)
        self.assertEqual(code, 200)
        self.assertNotIn("review", d)                     # your Quick-check queue never leaves the hub
        self.assertNotIn("review_left", d)
        with mock.patch.object(handbook, "section_at", return_value={"number": "1.1", "idx": 3}):
            self.assertEqual(self.get(self.closed, "/api/handbook/daily")[0], 404)
            code, body = self.get(self.opened, "/api/handbook/daily?i=4")
        self.assertEqual((code, json.loads(body)["number"]), (200, "1.1"))

    def test_set_handbook_unknown_link(self):
        with self.assertRaises(ValueError):
            share.set_handbook("nope", True)


if __name__ == "__main__":
    unittest.main()
