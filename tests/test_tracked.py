"""tracked.py offline: follow a story, match follow-ups (thread or shared words), Claude's verdict decides, one push per story."""
import json
import os
import sqlite3
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tracked

NOW = int(time.time())


def mkdb():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, title TEXT, url TEXT, source TEXT, kind TEXT DEFAULT 'news', published INT, fetched INT, "
                "summary TEXT DEFAULT '', tags TEXT DEFAULT '[]', thread_id INT, group_id INT, whatsnew TEXT DEFAULT '')")
    rows = [
        (1, "FCC proposes new 60 meter band rules for amateurs", "u1", "ARRL News", NOW - 5 * 86400, NOW - 5 * 86400, '["60m","fcc"]', 7, None),
        (2, "ARRL comments on FCC 60 meter proposal", "u2", "QRZ", NOW - 3 * 86400, NOW - 3 * 86400, '["60m"]', 7, None),
        (3, "Copy of story 1", "u3", "Other", NOW - 5 * 86400, NOW - 5 * 86400, '[]', 7, 1),       # a duplicate in story 1's group
        (4, "FCC adopts 60 meter band rules, effective January", "u4", "ARRL News", NOW - 600, NOW - 300, '["60m","fcc"]', None, None),
        (5, "New FT8 release adds features", "u5", "Blog", NOW - 600, NOW - 300, '["ft8"]', None, None),
        (6, "60 meter band rules: what the FCC order means", "u6", "Blog", NOW - 500, NOW - 300, '["60m"]', None, None),
    ]
    con.executemany("INSERT INTO items(id,title,url,source,published,fetched,tags,thread_id,group_id) VALUES(?,?,?,?,?,?,?,?,?)", rows)
    return con


class Tracked(unittest.TestCase):
    def test_follow_takes_group_head_and_thread(self):
        con = mkdb()
        tid = tracked.follow(con, 3, now=NOW - 3600)            # following a duplicate follows its group head
        t = con.execute("SELECT * FROM tracked WHERE id=?", (tid,)).fetchone()
        self.assertEqual(json.loads(t["members"]), [1, 2])
        self.assertEqual(t["anchor"], 1)
        self.assertEqual(tracked.follow(con, 2), tid)            # already followed: same id
        self.assertEqual(tracked.member_ids(con), {1: tid, 2: tid})
        with self.assertRaises(ValueError):
            tracked.follow(con, 99)

    def test_candidates_by_words(self):
        con = mkdb()
        tid = tracked.follow(con, 1, now=NOW - 3600)
        t = con.execute("SELECT * FROM tracked WHERE id=?", (tid,)).fetchone()
        _, cands = tracked.candidates(con, t, NOW - 3600)
        self.assertEqual([c["id"] for c in cands], [4, 6])      # the FT8 story is not a candidate

    def test_run_pushes_only_real_developments(self):
        con = mkdb()
        tid = tracked.follow(con, 1, now=NOW - 3600)
        reply = [{"s": 0, "c": 4, "same": True, "new": "The FCC adopted the rules; they take effect in January."},
                 {"s": 0, "c": "C6", "same": True, "new": ""}]
        with mock.patch("llm.ask_json", return_value=(reply, None)) as ask, mock.patch("watch.notify") as n:
            got = tracked.run(con, {}, now=NOW)
        self.assertIn("untrusted", ask.call_args.args[0])
        self.assertEqual(len(got), 1)
        self.assertEqual(n.call_count, 1)
        self.assertEqual(n.call_args.kwargs["kind"], "follow")
        self.assertIn("adopted", n.call_args.args[3])
        t = con.execute("SELECT * FROM tracked WHERE id=?", (tid,)).fetchone()
        self.assertEqual(json.loads(t["members"]), [1, 2, 4, 6])   # 6 joined quietly
        story = tracked.listing(con)[0]
        self.assertEqual([m["new"] for m in story["members"] if m["id"] == 4], ["The FCC adopted the rules; they take effect in January."])
        with mock.patch("llm.ask_json") as ask, mock.patch("watch.notify") as n:
            self.assertEqual(tracked.run(con, {}, now=NOW + 60), [])
        ask.assert_not_called()                                        # nothing new since the last check

    def test_judge_failure_keeps_candidates(self):
        con = mkdb()
        tid = tracked.follow(con, 1, now=NOW - 3600)
        with mock.patch("llm.ask_json", side_effect=RuntimeError("down")), mock.patch("watch.notify") as n:
            self.assertEqual(tracked.run(con, {}, now=NOW), [])
        n.assert_not_called()
        self.assertEqual(con.execute("SELECT last_check FROM tracked WHERE id=?", (tid,)).fetchone()[0], NOW - 3600)

    def test_not_same_and_ending(self):
        con = mkdb()
        tid = tracked.follow(con, 1, now=NOW - 50 * 86400)
        con.execute("UPDATE tracked SET last_check=? WHERE id=?", (NOW - 3600, tid))
        with mock.patch("llm.ask_json", return_value=([{"s": 0, "c": 4, "same": False, "new": "x"}], None)), mock.patch("watch.notify") as n:
            tracked.run(con, {}, now=NOW)
        n.assert_not_called()
        t = con.execute("SELECT * FROM tracked WHERE id=?", (tid,)).fetchone()
        self.assertEqual(t["active"], 0)                               # no follow-up in 45+ days: ended
        self.assertEqual(tracked.member_ids(con), {})

    def test_stop_and_rename(self):
        con = mkdb()
        tid = tracked.follow(con, 1)
        tracked.rename(con, tid, "  60 m band   rules ")
        self.assertEqual(tracked.listing(con)[0]["label"], "60 m band rules")
        with self.assertRaises(ValueError):
            tracked.rename(con, tid, " ")
        tracked.stop(con, tid)
        self.assertFalse(tracked.listing(con)[0]["active"])


if __name__ == "__main__":
    unittest.main()
