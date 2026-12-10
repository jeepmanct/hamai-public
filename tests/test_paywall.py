import unittest

import paywall


class PaywallTests(unittest.TestCase):
    def test_hosts_and_subdomains(self):
        self.assertTrue(paywall.is_paywalled("https://www.ft.com/content/x"))
        self.assertTrue(paywall.is_paywalled("https://feeds.bloomberg.com/a"))
        self.assertFalse(paywall.is_paywalled("https://notft.com/x"))
        self.assertFalse(paywall.is_paywalled("https://arxiv.org/abs/1"))

    def test_free_sibling_and_penalty(self):
        locked = {"url": "https://www.wsj.com/a", "source": "WSJ", "also": [
            {"title": "t1", "url": "https://www.nytimes.com/b", "source": "NYT"},
            {"title": "t2", "url": "https://techcrunch.com/c", "source": "TC"}]}
        lone = {"url": "https://www.wsj.com/a", "source": "WSJ", "also": []}
        paywall.annotate([locked, lone])
        self.assertEqual(locked["free"]["source"], "TC")
        self.assertEqual(paywall.penalty(locked), 0)
        self.assertIsNone(lone["free"])
        self.assertGreater(paywall.penalty(lone), 0)


if __name__ == "__main__":
    unittest.main()
