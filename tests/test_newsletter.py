"""Newsletter by email: owner invitations (double opt-in, never mails the newsletter unasked) and the Sunday email sections."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import newsletter
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ct_station
import share


class Invite(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        ps = [mock.patch.object(share, "SUBS_FILE", self.tmp / "subs.json"), mock.patch.object(share, "base_url", return_value="https://h.example/hub"),
              mock.patch.object(share, "_hits", {}), mock.patch.object(share, "secret", return_value=b"k" * 32)]
        self.sent = []
        ps.append(mock.patch.object(share, "send_mail_with_from", side_effect=lambda m: self.sent.append(m)))
        for p in ps:
            p.start()
            self.addCleanup(p.stop)

    def test_invite_then_confirm(self):
        rep = share.invite_subscribers("KC1ABC@Example.com, not-an-address\nkc1abc@example.com", "W1XYZ")
        self.assertEqual(rep, {"sent": ["kc1abc@example.com"], "already": [], "bad": ["not-an-address"]})
        self.assertEqual(share.subs(), [])                          # nobody is added before they confirm
        m = self.sent[0]
        self.assertIn("W1XYZ invited you", m["Subject"])
        token = m.get_content().split("/c/", 1)[1].split()[0]
        self.assertEqual(share.confirm_subscribe(token), "kc1abc@example.com")
        s = share.subs()[0]
        self.assertEqual((s["freq"], s["via"]), ("weekly", "owner"))  # Sunday email only
        self.assertEqual(share.invite_subscribers("kc1abc@example.com")["already"], ["kc1abc@example.com"])

    def test_limits(self):
        with self.assertRaises(ValueError):
            share.invite_subscribers("  ")
        with self.assertRaises(ValueError):
            share.invite_subscribers(" ".join(f"a{k}@x.org" for k in range(21)))


class Sections(unittest.TestCase):
    def test_email_sections(self):
        ct_station.use(self)
        n = {"contests": [{"name": "ARRL Sweepstakes SSB", "url": "https://c/1", "start": "2026-11-21T21:00Z", "end": "2026-11-23T03:00Z", "near": False}],
             "dxpeditions": [{"call": "3X4U", "where": "Guinea", "dates": "Nov 11-24, 2026", "url": "https://d/1", "live": True, "best": "10m", "bearing": 100, "start": "2026-11-11"}],
             "software": [{"program": "Hamlib", "version": "4.7", "url": "https://s/1", "notes": "Fixes <b>"}],
             "fcc": [{"name": "26-169", "title": "D2D", "url": "https://f/1", "deadline": "2026-12-07", "deadline_kind": "Comments due", "new": []}],
             "local": {"level": "Level 0 – Inactive", "posts": [{"title": "Net tonight", "url": "https://l/1", "source": "GBARC"}], "down": ["KB1AAA"]}}
        t, h = newsletter.email_sections(n)
        self.assertIn("ARRL Sweepstakes SSB: Sat 4:00 PM to Sun 10:00 PM ET", t)
        self.assertIn("beam 100° · open up to 10m", t)
        self.assertIn("Comments due Mon Dec 7", t)
        self.assertIn("reported down: KB1AAA", t)
        self.assertIn("Fixes &lt;b&gt;", h)                        # escaped in the HTML part
        self.assertEqual(newsletter.email_sections({"contests": [], "dxpeditions": [], "software": [], "fcc": [], "local": {}}), ("", ""))


if __name__ == "__main__":
    unittest.main()
