"""missed.py offline: which links on a reference story count as original sources, and how covered / only-theirs is decided."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import missed

PAGE = """<html><head><link href="https://use.typekit.net/x.css"></head><body><nav><a href="https://www.arrl.org/membership">Join</a></nav>
<article><p>The <a href="https://www.fhnsa.org/events">Florida Historic Naval Ship Association</a> and
<a href="https://biara.org/">BIARA</a> are on the air. Look them up on <a href="https://www.qrz.com/db/W4X">QRZ</a>.
<a href="https://cdn.example.net/pic.jpg">photo</a> <a href="https://already-followed.org/post">old friend</a></p></article>
<footer><a href="https://www.facebook.com/arrl">Facebook</a></footer></body></html>"""


class Missed(unittest.TestCase):
    def test_origin_domains(self):
        with mock.patch.object(missed.discover, "safe_get", return_value=(PAGE, "https://www.arrl.org/news/view/x")):
            self.assertEqual(missed.origin_domains("https://www.arrl.org/news/view/x", {"already-followed.org"}), ["fhnsa.org", "biara.org"])

    def test_run_splits_covered_and_only(self):
        refs = [{"source": "ARRL News", "title": "Icom IC-7300MK2 now shipping in the US", "url": "a", "published": 1000, "snippet": ""},
                {"source": "Amateur Radio Newsline", "title": "UK full licensees gain broader 2m use", "url": "b", "published": 1000, "snippet": ""},
                {"source": "Amateur Radio Newsline", "title": "Swift observatory ends 22-year run", "url": "c", "published": 1000, "snippet": ""}]
        cands = {"a": [{"title": "The new Icom IC-7300MK2 is now shipping in the US", "source": "Ham Radio Outlet", "url": "x"}],
                 "b": [{"title": "Ofcom changes for Full licence holders on 2m", "source": "RSGB News", "url": "y"}], "c": []}
        with mock.patch.object(missed, "ref_stories", return_value=refs), \
                mock.patch.object(missed, "candidates", side_effect=lambda con, r: cands[r["url"]]), \
                mock.patch.object(missed, "judge", return_value={0: 0}) as j, \
                mock.patch.object(missed, "origin_domains", return_value=[]), \
                mock.patch.object(missed.discover, "known_domains", return_value=set()):
            rep = missed.run(dry=True, now=1000)
        self.assertEqual(j.call_args[0][0][0][0]["url"], "b")          # only the unclear one went to the model
        self.assertEqual((rep["refs"], rep["covered"]), (3, 2))
        self.assertEqual([r["url"] for r in rep["only"]], ["c"])
        self.assertEqual(sorted(m["by"] for m in rep["matches"]), ["Ham Radio Outlet", "RSGB News"])


if __name__ == "__main__":
    unittest.main()
