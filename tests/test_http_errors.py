"""Bad input to a GET route is the caller's mistake: it must answer 4xx, not 500.

Found 2026-11-12 by hitting every route on the live app: /api/topic, /api/timeline, /api/reader, /api/course and /api/agent answered 500 for a bad tag,
name or id. POST already mapped ValueError to 400; GET did not. A 500 also counts as a server error in the usage stats.
Only routes that validate before touching the database are used here, so the test needs no data.
"""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import app


def get(port, path):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class BadInput(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.old_pw = app.PW_FILE
        app.PW_FILE = Path(cls.tmp.name) / "no-password"    # gate() lets everything through when the file is absent
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        app.PW_FILE = cls.old_pw
        cls.tmp.cleanup()

    def test_unknown_timeline_name_is_a_client_error(self):
        code, body = get(self.port, "/api/timeline?name=does-not-exist")
        self.assertEqual(code, 400, body)
        self.assertIn("error", json.loads(body))

    def test_bad_topic_tag_is_a_client_error(self):
        code, body = get(self.port, "/api/topic?tag=%00")
        self.assertEqual(code, 400, body)

    def test_non_numeric_parameter_is_a_client_error(self):
        for path in ("/api/items?days=abc", "/api/items?limit=abc"):
            code, body = get(self.port, path)
            self.assertEqual(code, 400, (path, body))

    def test_unknown_api_path_is_404_not_500(self):
        code, _ = get(self.port, "/api/definitely-not-a-route")
        self.assertEqual(code, 404)


if __name__ == "__main__":
    unittest.main()
