"""webnews.py parsing, offline."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import webnews

SOLAR = """<!-- News ENTRY START --><table><tr><td><center><font size="5" face="arial">
Storm Watch
</b></font></td></tr><tr><td><font size="4">
December 1, 2026 @ 20:15 UTC
</font></td></tr><tr><td>A coronal hole &amp; wind.<p><a href="index.htm">Back to Home</a></td></tr></table><!-- News ENTRY END -->"""
DX = """<a class="x" href="./g/425eng/c/AbC-1"><div class="t1"><span class="o1">425 DX News #1856</span></div><div class="Wz">28 November 2026 ARI DX Bulletin ====== text</div></a>
<a class="x" href="./g/425eng/c/zzz"><div class="t1"><span class="o1">Question</span></div><div class="Wz">no date here</div></a>"""


class Parse(unittest.TestCase):
    def test_solarham(self):
        self.assertEqual(webnews.parse_solarham(SOLAR, "https://s.example/news.htm"),
                         [("Storm Watch (December 1)", "https://s.example/news.htm#202612012015", "2026-12-01T20:15:00Z", "A coronal hole & wind.")])

    def test_425dxn_keeps_dated_bulletins_once(self):
        out = webnews.parse_425dxn(DX + DX, "https://groups.google.com/g/425eng")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][:3], ("425 DX News #1856, 28 November 2026", "https://groups.google.com/g/425eng/c/AbC-1", "2026-11-28T00:00:00Z"))

    def test_arrl_letter(self):
        self.assertEqual(webnews.letter_issues('<a href="arrlletterissue?issue=2026-11-25"><a href="arrlletterissue?issue=2026-12-03">'), ["2026-12-03", "2026-11-25"])
        item = webnews.letter_item("2026-12-03", "<p>menu</p><h1>In this Issue:</h1><h4>Announcements</h4>", "https://www.arrl.org/arrlletter")
        self.assertEqual(item, ("The ARRL Letter, December 3, 2026", "https://www.arrl.org/arrlletterissue?issue=2026-12-03", "2026-12-03T00:00:00Z", "In this Issue: Announcements"))

    def test_failures_are_reported_not_raised(self):
        with mock.patch.object(webnews.requests, "get", side_effect=OSError("down")):
            self.assertEqual(webnews.fetch({"parser": "solarham", "url": "https://s.example/"}), ([], "down"))
        with mock.patch.object(webnews, "_get", return_value="<html></html>"):
            self.assertIn("no stories", webnews.fetch({"parser": "425dxn", "url": "https://s.example/"})[1])


if __name__ == "__main__":
    unittest.main()
