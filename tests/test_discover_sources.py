"""discover.py source helpers: feed choice skips comment feeds, kinds for added feeds, YouTube handle check."""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import discover


class Helpers(unittest.TestCase):
    def test_find_feed_skips_comments(self):
        page = ('<link rel="alternate" type="application/rss+xml" href="https://b.example/comments/feed/">'
                '<link rel="alternate" type="application/rss+xml" href="https://b.example/feed/">')
        self.assertEqual(discover.find_feed(page, "https://b.example/")[0], "https://b.example/feed/")

    def test_feed_kind(self):
        k = discover.feed_kind
        self.assertEqual([k("https://www.youtube.com/feeds/videos.xml?channel_id=UCx"), k("https://www.reddit.com/r/qrp/.rss"),
                          k("https://github.com/a/b/releases.atom"), k("https://x.example/podcast/feed"), k("https://x.example/feed/")],
                         ["video", "community", "code", "podcast", "blog"])

    def test_verify_youtube(self):
        page = '<meta property="og:title" content="Some Ham">..."externalId":"UCabcdefghijklmnopqrstuv"...'
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        feed = f'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Antenna day</title><link href="https://y/1"/><published>{now}</published></entry></feed>'
        with mock.patch.object(discover, "safe_get", side_effect=[(page, ""), (feed, "")]):
            v = discover.verify_youtube("@someham")
        self.assertEqual((v[0], v[1]), ("Some Ham (YouTube)", "https://www.youtube.com/feeds/videos.xml?channel_id=UCabcdefghijklmnopqrstuv"))
        with mock.patch.object(discover, "safe_get", return_value=("no id here", "")):
            self.assertIsNone(discover.verify_youtube("@nobody"))


if __name__ == "__main__":
    unittest.main()
