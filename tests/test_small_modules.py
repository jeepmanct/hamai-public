"""Pure-logic tests for modules that had none: toolreleases, deprecations, scoreeval, advisories, repair."""
import unittest
from unittest import mock

import repair
import scoreeval


class Agree(unittest.TestCase):
    def test_summary_numbers(self):
        s = scoreeval.agree({1: 3, 2: 4}, {1: 3, 2: 5}, [1, 2])
        self.assertIn("n=2", s)
        self.assertIn("exact 50%", s)
        self.assertIn("within 1: 100%", s)
        self.assertIn("+0.50", s)

    def test_missing_and_zero_scores_are_skipped(self):
        self.assertEqual(scoreeval.agree({1: 3, 2: 3}, {1: None, 2: 0}, [1, 2]), "no scores")
        self.assertEqual(scoreeval.agree({1: 3}, {}, [1]), "no scores")

    def test_negative_bias_is_signed(self):
        self.assertIn("-1.00", scoreeval.agree({1: 5}, {1: 4}, [1]))


class Propose(unittest.TestCase):
    FEED = {"url": "https://example.org/feed.xml"}

    def test_redirected_feed_is_followed(self):
        with mock.patch.object(repair, "looks_alive", return_value=("https://example.org/new.xml", [1])):
            self.assertEqual(repair.propose(self.FEED, 3), ("https://example.org/new.xml", "the feed URL now redirects here"))

    def test_working_feed_means_transient_failure(self):
        with mock.patch.object(repair, "looks_alive", return_value=("https://example.org/feed.xml/", [1])):
            self.assertIsNone(repair.propose(self.FEED, 3))     # trailing slash alone is not a change

    def test_site_offers_a_different_working_feed(self):
        found = ("name", "https://example.org/atom.xml", [[("A post title", 0)]])
        with mock.patch.object(repair, "looks_alive", return_value=None), mock.patch.object(repair.discover, "verify_site", return_value=found):
            url, why = repair.propose(self.FEED, 3)
        self.assertEqual(url, "https://example.org/atom.xml")
        self.assertIn("A post title", why)

    def test_long_dead_feed_is_reported_without_a_replacement(self):
        with mock.patch.object(repair, "looks_alive", side_effect=OSError), mock.patch.object(repair.discover, "verify_site", return_value=None):
            url, why = repair.propose(self.FEED, 30)
        self.assertIsNone(url)
        self.assertIn("30 days", why)

    def test_recently_dead_feed_is_left_alone(self):
        with mock.patch.object(repair, "looks_alive", return_value=None), mock.patch.object(repair.discover, "verify_site", return_value=None):
            self.assertIsNone(repair.propose(self.FEED, 5))
            self.assertIsNone(repair.propose(self.FEED, None))


if __name__ == "__main__":
    unittest.main()
