import sqlite3
import time
import unittest

import collector
import discover


class Urls(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.executescript("""CREATE TABLE items(url TEXT PRIMARY KEY,title,source,kind,published,fetched,snippet);
            CREATE TABLE discoveries(id INTEGER PRIMARY KEY, kind,key UNIQUE,name,url,blurb,evidence,extra,score,ts,status DEFAULT 'new');""")

    def test_store_skips_non_web_links(self):
        now = int(time.time())
        n = collector.store(self.con, "S", "blog", [("Bad", "javascript:alert(1)", "", "x"), ("Data", "data:text/html,hi", "", "x"),
                                                     ("Good", "https://ok.example/p", "", "x")], now)
        self.assertEqual(n, 1)
        self.assertEqual([r[0] for r in self.con.execute("SELECT url FROM items")], ["https://ok.example/p"])

    def test_discovery_add_refuses_non_web_links(self):
        self.assertEqual(discover.add(self.con, "agent", "k1", "Evil", "javascript:alert('github.com/')", "b", "e", 5), 0)
        self.assertEqual(discover.add(self.con, "agent", "k2", "Fine", "https://github.com/a/b", "b", "e", 5), 1)


if __name__ == "__main__":
    unittest.main()


class ModelNameDedupe(unittest.TestCase):
    def test_vendor_prefix_is_the_same_model(self):
        import discover
        self.assertEqual(discover.norm_name("Claude Fable 5.2"), discover.norm_name("Fable 5.2"))
        self.assertEqual(discover.norm_name("org/Fable-5.2"), "fable 5.2")
        self.assertNotEqual(discover.norm_name("Fable 5.2"), discover.norm_name("Fable 5.1"))
