"""radioalerts.py, mailnews.py and the bulletin splitters, offline."""
import email
import json
import os
import sys
import unittest
from email import policy

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mailnews
import radioalerts
import webnews

NOW = 1796392800   # 2026-12-04T14:00:00Z


def spot(call, band="20m", country="", time="2026-12-04T13:55"):
    return {"call": call, "band": band, "khz": 14025.0, "country": country, "time": time, "spotter": "K1ABC", "note": ""}


class DxWatch(unittest.TestCase):
    def test_terms(self):
        self.assertEqual(radioalerts.clean(["3Y0L", "3y0l", " VK9* ", "x", "*", "<b>", "Japan"]), ["3Y0L", "VK9*", "Japan"])
        self.assertEqual(radioalerts.clean("nope"), [])

    def test_match(self):
        self.assertTrue(radioalerts.match("3Y0L", spot("3Y0L/P")))
        self.assertFalse(radioalerts.match("3Y0L", spot("3Y0LX")))
        self.assertTrue(radioalerts.match("VK9*", spot("VK9XY")))
        self.assertTrue(radioalerts.match("japan", spot("JA1AA", country="Japan")))
        self.assertFalse(radioalerts.match("Oman", spot("YO1AA", country="Romania")))

    def test_due_once_per_call_and_band(self):
        data = {"dx": [spot("VK9XY"), spot("VK9XY"), spot("VK9XY", "40m"), spot("VK9OLD", time="2026-12-04T09:00")], "pota": []}
        out = radioalerts.dx_due(data, ["VK9*"], {"dxw:VK9XY:40m": NOW - 60}, NOW)
        self.assertEqual([o[0] for o in out], ["dxw:VK9XY:20m"])


class Bulletins(unittest.TestCase):
    def test_425(self):
        page = ("<div>4 2 5  D X  N E W S<br><br>D4     - Ivo is now  active from the is-<br>         land until 2 December. QSL via LZ1JZ.<br>"
                "VU     - Datta is active.<br><br>CQ WW CONTEST ---> list<br>ZZ     - not a story<br></div>")
        out = webnews.split_425(page, "https://g.example/c/1", "2026-11-28T00:00:00Z", "#1856")
        self.assertEqual([e[1] for e in out], ["https://g.example/c/1#D4", "https://g.example/c/1#VU"])
        self.assertEqual(out[0][0], "DX D4: Ivo is now active from the island until 2 December.")

    def test_letter(self):
        h = '<h1 class="last-child">%s</h1><p>%s</p>'
        page = h % ("In this Issue:", "x" * 200) + h % ("New Book", "words " * 40) + h % ("Save the Date", "y" * 200)
        out = webnews.split_letter(page, "https://a.example/i?issue=1", "2026-12-03T00:00:00Z")
        self.assertEqual([(e[0], e[1]) for e in out], [("New Book", "https://a.example/i?issue=1#new-book")])

    def test_fedreg(self):
        raw = json.dumps({"results": [{"title": "Environment rules", "html_url": "https://f.example/1", "publication_date": "2026-11-17", "abstract": "NEPA"},
                                      {"title": "Amateur Radio Service", "html_url": "https://f.example/2", "publication_date": "2026-11-18", "type": "Rule"}]})
        self.assertEqual([e[0] for e in webnews.parse_fedreg(raw)], ["FCC Rule: Amateur Radio Service"])
        self.assertEqual(len(webnews.parse_fedreg(raw, every=True)), 2)


class Mail(unittest.TestCase):
    LETTERS = [{"from": "news@dx.example", "name": "DX Letter", "url": "https://dx.example/archive"}]

    def msg(self, sender):
        return email.message_from_string(f"From: DX <{sender}>\nSubject: Issue 5\nDate: Thu, 03 Dec 2026 10:00:00 +0000\nMessage-ID: <a@b>\n\n"
                                         "Hello me@private.example see https://dx.example/u?code=SECRET for news.\n", policy=policy.default)

    def test_listed_sender_without_links_or_addresses(self):
        name, kind, e = mailnews.item(self.msg("news@dx.example"), self.LETTERS)
        self.assertEqual((name, kind, e[0]), ("DX Letter", "news", "Issue 5"))
        self.assertTrue(e[1].startswith("https://dx.example/archive#mail-"))
        self.assertNotIn("SECRET", e[3])
        self.assertNotIn("private.example", e[3])

    def test_other_senders_ignored(self):
        self.assertIsNone(mailnews.item(self.msg("spam@else.example"), self.LETTERS))


if __name__ == "__main__":
    unittest.main()
