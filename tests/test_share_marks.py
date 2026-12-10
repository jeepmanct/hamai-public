"""A shared viewer's own saves and votes: kept per link, shown back on stories, never written to the owner's items."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import share


class Fake:
    def __init__(self):
        self.sent = None

    def send(self, code, body, ctype, extra=None):
        self.sent = (code, json.loads(body))


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, saved INTEGER DEFAULT 0, fb REAL)")
    con.execute("INSERT INTO items(id) VALUES (1),(2)")
    return con


class Marks(unittest.TestCase):
    def setUp(self):
        share._hits.clear()
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for name, val in (("STATE_FILE", Path(d.name) / "state.json"),):
            p = mock.patch.object(share, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.con = mem()

    def post(self, what, body, link=None, lid="A"):
        h = Fake()
        with mock.patch.object(share.db, "connect", return_value=self.con):
            share.mark_post(h, link or {"id": lid, "tabs": []}, what, body, "9.9.9.9")
        return h.sent

    def test_vote_and_save_round_trip_per_link(self):
        self.assertEqual(self.post("vote", {"id": 1, "vote": 1})[0], 200)
        self.assertEqual(self.post("save", {"id": 2, "saved": True})[0], 200)
        st = share.link_state("A")
        self.assertEqual((st["vote"], st["saved"]), ({1: 1}, {2}))
        other = share.link_state("B")
        self.assertEqual((other["vote"], other["saved"]), ({}, set()))

    def test_vote_zero_clears_and_unsave_removes(self):
        self.post("vote", {"id": 1, "vote": -1})
        self.post("vote", {"id": 1, "vote": 0})
        self.post("save", {"id": 1, "saved": True})
        self.post("save", {"id": 1, "saved": False})
        st = share.link_state("A")
        self.assertEqual((st["vote"], st["saved"]), ({}, set()))

    def test_owner_data_is_never_touched(self):
        self.post("save", {"id": 1, "saved": True})
        self.post("vote", {"id": 1, "vote": 1})
        r = self.con.execute("SELECT saved, fb FROM items WHERE id=1").fetchone()
        self.assertEqual((r["saved"], r["fb"]), (0, None))

    def test_bad_input(self):
        self.assertEqual(self.post("vote", {"id": 1, "vote": 5})[0], 400)
        self.assertEqual(self.post("vote", {"id": "x", "vote": 1})[0], 400)
        self.assertEqual(self.post("vote", {"id": 99, "vote": 1})[0], 404)

    def test_limit_per_link(self):
        with mock.patch.object(share, "STATE_MAX", 2):
            self.con.execute("INSERT INTO items(id) VALUES (3)")
            self.assertEqual(self.post("save", {"id": 1, "saved": True})[0], 200)
            self.assertEqual(self.post("save", {"id": 2, "saved": True})[0], 200)
            self.assertEqual(self.post("save", {"id": 3, "saved": True})[0], 429)
            self.assertEqual(self.post("save", {"id": 1, "saved": False})[0], 200)   # removing still works at the limit
            self.assertEqual(self.post("save", {"id": 3, "saved": True})[0], 200)

    def test_tab_restricted_link(self):
        self.assertEqual(self.post("save", {"id": 1, "saved": True}, link={"id": "A", "tabs": ["bands"]})[0], 403)
        self.assertEqual(self.post("save", {"id": 1, "saved": True}, link={"id": "A", "tabs": ["news"]})[0], 200)

    def test_overlay_marks_every_story_shaped_object(self):
        st = {"saved": {2}, "vote": {1: -1}}
        data = {"items": [{"id": 1, "saved": 0, "vote": 0}, {"id": 2, "saved": 0, "vote": 0}], "other": {"id": 3, "title": "no saved key"}}
        out = share.overlay(data, st)
        self.assertEqual([(i["saved"], i["vote"]) for i in out["items"]], [(0, -1), (1, 0)])
        self.assertNotIn("saved", out["other"])

    def test_revoking_a_link_forgets_its_marks(self):
        self.post("save", {"id": 1, "saved": True})
        with mock.patch.object(share, "LINKS_FILE", share.STATE_FILE.with_name("links.json")):
            share.revoke_link("A")
        self.assertEqual(share.link_state("A")["saved"], set())

    def test_summary_counts(self):
        self.post("vote", {"id": 1, "vote": 1})
        self.post("vote", {"id": 2, "vote": -1})
        self.post("save", {"id": 1, "saved": True})
        self.assertEqual(share.vote_summary()["A"], {"up": 1, "down": 1, "saves": 1, "rated": 0, "follows": 0})


if __name__ == "__main__":
    unittest.main()


class Hardening(unittest.TestCase):
    def test_client_typed_forwarded_for_entries_are_ignored(self):
        h = share.H.__new__(share.H)
        h.client_address = ("127.0.0.1", 1)
        h.headers = {"X-Forwarded-For": "6.6.6.6, 203.0.113.9"}
        self.assertEqual(h.ip(), "203.0.113.9")
        h.headers = {}
        self.assertEqual(h.ip(), "127.0.0.1")

    def test_json_list_body_is_a_400_not_a_crash(self):
        h = Fake()
        h.authed = lambda t: {"id": "A", "tabs": []}
        h.headers = {"Content-Type": "application/json"}
        h.ip = lambda: "1.1.1.1"
        with mock.patch.object(share, "log_access"):
            share.link_post(h, "tok", "vote", b"[1,2]")
        self.assertEqual(h.sent[0], 400)


class Taste(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = mock.patch.object(share, "STATE_FILE", Path(d.name) / "state.json")
        p.start()
        self.addCleanup(p.stop)
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, category TEXT, source TEXT, tags TEXT, title TEXT, url TEXT)")
        for i in range(1, 11):
            self.con.execute("INSERT INTO items VALUES(?,?,?,?,?,?)", (i, "agents" if i <= 5 else "policy", "S", json.dumps(["mcp"] if i <= 5 else ["law"]), f"t{i}", f"u{i}"))

    def stories(self):
        return [{"id": 100, "importance": 3, "category": "policy", "source": "X", "tags": ["law"]},
                {"id": 101, "importance": 3, "category": "agents", "source": "Y", "tags": ["mcp"]}]

    def test_needs_enough_marks(self):
        st = {"saved": {1, 2}, "vote": {}}
        self.assertEqual([i["id"] for i in share.taste_adjust(self.con, self.stories(), st)], [100, 101])

    def test_liked_topics_move_up_and_disliked_move_down(self):
        st = {"saved": {1, 2, 3}, "vote": {4: 1, 6: -1, 7: -1}}
        self.assertEqual([i["id"] for i in share.taste_adjust(self.con, self.stories(), st)], [101, 100])

    def test_it_never_outweighs_about_one_star(self):
        st = {"saved": {1, 2, 3, 4, 5, 1}, "vote": {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: -1}}
        low_agents = {"id": 101, "importance": 1, "category": "agents", "source": "Y", "tags": ["mcp"]}
        policy = {"id": 100, "importance": 3, "category": "policy", "source": "X", "tags": ["law"]}
        self.assertEqual([i["id"] for i in share.taste_adjust(self.con, [policy, low_agents], st)], [100, 101])

    def test_liked_stories_counts_people_not_marks(self):
        share.set_state("A", "save", 1, True)
        share.set_state("A", "vote", 1, 1)       # same person, same story: still one
        share.set_state("B", "vote", 1, 1)
        share.set_state("B", "vote", 2, -1)      # a thumbs-down is not a favourite
        out = share.liked_stories(self.con)
        self.assertEqual([(c["id"], c["n"]) for c in out], [(1, 2)])


class LaterAndFollows(Marks):
    def test_read_later_is_kept_separately_from_saves(self):
        self.assertEqual(self.post("later", {"id": 1, "on": True})[0], 200)
        self.assertEqual(self.post("save", {"id": 2, "saved": True})[0], 200)
        st = share.link_state("A")
        self.assertEqual((st["later"], st["saved"]), ({1}, {2}))
        self.post("later", {"id": 1, "on": False})
        self.assertEqual(share.link_state("A")["later"], set())

    def test_follow_list_is_per_link_and_validated(self):
        self.assertEqual(share.set_follow("A", "mcp", True), ["mcp"])
        self.assertEqual(share.set_follow("A", "mcp", True), ["mcp"])         # no duplicates
        self.assertEqual(share.set_follow("B", "law", True), ["law"])
        self.assertEqual(share.link_state("A")["follow"], ["mcp"])
        self.assertEqual(share.set_follow("A", "mcp", False), [])
        self.assertTrue(share.FOLLOW_RE.match("gpt-5.1") and not share.FOLLOW_RE.match("a;b") and not share.FOLLOW_RE.match("x" * 25))

    def test_follow_limit(self):
        with mock.patch.object(share, "FOLLOW_MAX", 2):
            share.set_follow("A", "a", True)
            share.set_follow("A", "b", True)
            self.assertIsNone(share.set_follow("A", "c", True))
            self.assertEqual(share.set_follow("A", "a", False), ["b"])

    def test_following_flag_and_later_flag_are_overlaid(self):
        st = {"saved": set(), "later": {1}, "follow": ["mcp"], "vote": {}}
        data = [{"id": 1, "saved": 0, "vote": 0, "later": 0, "following": False, "title": "New MCP release", "tags": []},
                {"id": 2, "saved": 0, "vote": 0, "later": 0, "following": True, "title": "Other", "tags": ["law"]}]
        out = share.overlay(data, st)
        self.assertEqual([(i["later"], i["following"]) for i in out], [(1, True), (0, False)])   # the owner's own flag is replaced


class StripOwnerJs(unittest.TestCase):
    def test_marked_functions_become_empty_stubs(self):
        h = "x /*@owner:selfTab:async*/async function selfTab() {\n  big();\n}\n/*@end*/ y /*@owner:lookSheet:sync*/function lookSheet() {\n  big();\n}\n/*@end*/ z"
        out = share.strip_owner_js(h)
        self.assertEqual(out, "x async function selfTab() {} y function lookSheet() {} z")

    def test_real_page_shrinks_and_every_marker_is_closed(self):
        h = (share.ROOT / "static" / "index.html").read_text()
        self.assertEqual(h.count("/*@owner:"), h.count("/*@end*/"))
        out = share.strip_owner_js(h)
        self.assertNotIn("/*@owner:", out)
        self.assertLess(len(out), len(h) - 40000)
        for name in ("selfTab", "adminTab", "shareTab"):
            self.assertIn(f"function {name}() {{}}", out)
