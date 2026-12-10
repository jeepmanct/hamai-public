"""deepscan.py helpers: rounds rotate through the term lists; the same show on two platforms is recognised."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import deepscan


class Helpers(unittest.TestCase):
    def test_rotate_covers_everything(self):
        seq = list(range(10))
        seen = set()
        for r in range(5):
            seen |= set(deepscan.rotate(seq, r, 3))
        self.assertEqual(seen, set(seq))
        self.assertEqual(deepscan.rotate([], 3, 2), [])
        self.assertEqual(deepscan.rotate([1, 2], 0, 5), [1, 2])

    def test_norm_matches_platform_twins(self):
        n = deepscan.norm
        self.assertEqual(n("AmateurLogic.TV (YouTube)"), n("AmateurLogic.TV"))
        self.assertEqual(n("Ham Radio Workbench Podcast"), n("Ham Radio Workbench (YouTube)"))
        self.assertNotEqual(n("KE9V"), n("K0NR"))

    def test_feed_title(self):
        self.assertEqual(deepscan.feed_title("<rss><channel><title> The  Show </title></channel></rss>"), "The Show")
        self.assertEqual(deepscan.feed_title('<feed xmlns="http://www.w3.org/2005/Atom"><title>Chan</title></feed>'), "Chan")
        self.assertIsNone(deepscan.feed_title("not xml"))


if __name__ == "__main__":
    unittest.main()
