"""creds.py: secrets stay on disk (mode 600), blank fields keep what is saved, the browser only learns set/not set;
the credentials routes refuse anything that is not via Tailscale serve or on the Pi itself."""
import json
import os
import stat
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import app
import creds


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(creds, "PATH", Path(self.tmp.name) / "credentials.json")
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_save_keep_clear(self):
        pub = creds.save({"qrz_logbook_key": " ABCD-1234 ", "callsign": "w1xyz", "bogus": "x"})
        self.assertEqual(pub, {"qrz_logbook_key": True, "qrz_username": "", "qrz_password": False, "callsign": "W1XYZ"})
        self.assertEqual(stat.S_IMODE(os.stat(creds.PATH).st_mode), 0o600)
        creds.save({"qrz_logbook_key": "", "qrz_username": "w1xyz"})          # blank keeps the saved key
        self.assertEqual(creds.get("qrz_logbook_key"), "ABCD-1234")
        self.assertNotIn("bogus", json.loads(creds.PATH.read_text()))
        creds.save({"clear": ["qrz_logbook_key"]})
        self.assertEqual(creds.get("qrz_logbook_key"), "")
        with self.assertRaises(ValueError):
            creds.save({"qrz_password": "a\nb"})

    def test_logbook_status_parse(self):
        creds.save({"qrz_logbook_key": "K"})
        r = mock.Mock(text="RESULT=OK&COUNT=1234&CONFIRMED=567&CALLSIGN=W1XYZ", raise_for_status=lambda: None)
        with mock.patch.object(creds.requests, "post", return_value=r):
            self.assertEqual(creds.test_qrz_logbook(), {"ok": True, "detail": "Logbook W1XYZ: 1234 QSOs, 567 confirmed."})
        r.text = "RESULT=AUTH&REASON=invalid api key"
        with mock.patch.object(creds.requests, "post", return_value=r):
            self.assertEqual(creds.test_qrz_logbook()["ok"], False)


class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.old_pw, app.PW_FILE = app.PW_FILE, Path(cls.tmp.name) / "no-password"
        cls.p = mock.patch.object(creds, "PATH", Path(cls.tmp.name) / "credentials.json")
        cls.p.start()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.p.stop()
        app.PW_FILE = cls.old_pw
        cls.tmp.cleanup()

    def call(self, path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}{path}", data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_local_can_save_and_never_reads_secret(self):
        code, j = self.call("/api/creds", {"qrz_logbook_key": "SECRET"})
        self.assertEqual((code, j["qrz_logbook_key"]), (200, True))
        code, j = self.call("/api/creds")
        self.assertNotIn("SECRET", json.dumps(j))

    def test_lan_is_refused(self):
        with mock.patch.object(app.H, "tailnet_or_local", return_value=False):
            self.assertEqual(self.call("/api/creds")[0], 403)
            self.assertEqual(self.call("/api/creds", {"qrz_logbook_key": "X"})[0], 403)


if __name__ == "__main__":
    unittest.main()
