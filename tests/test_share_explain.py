"""Explain on a share link: cached ones are free, new ones are capped, and nothing else about the link becomes writable."""
import json
import sqlite3
import unittest
from unittest import mock

import share


class Fake:
    def __init__(self):
        self.sent = None

    def send(self, code, body, ctype, extra=None):
        self.sent = (code, json.loads(body))


def mem(explain=""):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, explain TEXT)")
    con.execute("INSERT INTO items VALUES(1, ?)", (explain,))
    return con


class ExplainPost(unittest.TestCase):
    def setUp(self):
        share._hits.clear()
        self.calls = []
        share._handlers["_explain"] = lambda i: self.calls.append(i) or "plain words"
        self.used = {"link": 0, "all": 0}
        share._handlers["_topic_overview"] = lambda tag: self.calls.append(tag) or "a briefing"
        for name, val in (("used_today", lambda lid, field: self.used["link"]), ("used_all_today", lambda field: self.used["all"]),
                          ("bump", lambda *a: None), ("cfg", lambda: {})):
            p = mock.patch.object(share, name, val)
            p.start()
            self.addCleanup(p.stop)

    def post(self, body, link=None, con=None):
        h = Fake()
        with mock.patch.object(share.db, "connect", return_value=con or mem()):
            share.explain_post(h, link or {"id": "L", "tabs": []}, body, "1.2.3.4")
        return h.sent

    def test_new_explanation_is_generated(self):
        code, out = self.post({"id": 1})
        self.assertEqual((code, out["explanation"], self.calls), (200, "plain words", [1]))

    def test_cached_explanation_costs_nothing_and_ignores_the_cap(self):
        self.used["link"] = 99
        code, out = self.post({"id": 1}, con=mem("already written"))
        self.assertEqual((code, out["explanation"], self.calls), (200, "already written", []))

    def test_per_link_cap(self):
        self.used["link"] = 10
        self.assertEqual(self.post({"id": 1})[0], 429)
        self.assertEqual(self.calls, [])

    def test_overall_daily_cap(self):
        self.used["all"] = 60
        self.assertEqual(self.post({"id": 1})[0], 429)
        self.assertEqual(self.calls, [])

    def test_budget_pause(self):
        con = mem()
        con.execute("CREATE TABLE usage (ts INTEGER, cost_usd REAL)")
        con.execute("INSERT INTO usage VALUES(9999999999, 8)")
        with mock.patch.object(share, "cfg", return_value={"monthly_budget_usd": 10}), mock.patch("llm.month_start", return_value=0):
            code, out = self.post({"id": 1}, con=con)
        self.assertEqual(code, 429)
        self.assertIn("paused", out["error"])
        self.assertEqual(self.calls, [])

    def test_link_without_story_tabs_is_refused(self):
        self.assertEqual(self.post({"id": 1}, link={"id": "L", "tabs": ["bands"]})[0], 403)
        self.assertEqual(self.post({"id": 1}, link={"id": "L", "tabs": ["today"]})[0], 200)

    def test_bad_and_unknown_ids(self):
        self.assertEqual(self.post({"id": "x"})[0], 400)
        self.assertEqual(self.post({"id": 5})[0], 404)

    def test_llm_budget_error_is_a_429(self):
        share._handlers["_explain"] = mock.Mock(side_effect=PermissionError("budget"))
        self.assertEqual(self.post({"id": 1})[0], 429)


def topics(text=None):
    con = mem()
    con.execute("CREATE TABLE topics (tag TEXT, day TEXT, text TEXT)")
    if text:
        con.execute("INSERT INTO topics VALUES('mcp', ?, ?)", (share.time.strftime("%Y-%m-%d"), text))
    return con


class OverviewPost(ExplainPost):
    def post_ov(self, body, link=None, con=None):
        h = Fake()
        with mock.patch.object(share.db, "connect", return_value=con or topics()):
            share.overview_post(h, link or {"id": "L", "tabs": []}, body, "1.2.3.4")
        return h.sent

    def test_generates_and_returns_the_briefing(self):
        code, out = self.post_ov({"tag": "mcp"})
        self.assertEqual((code, out["overview"], self.calls), (200, "a briefing", ["mcp"]))

    def test_todays_cached_overview_is_free(self):
        self.used["link"] = 99
        code, out = self.post_ov({"tag": "mcp"}, con=topics("cached text"))
        self.assertEqual((code, out["overview"], self.calls), (200, "cached text", []))

    def test_caps(self):
        self.used["link"] = 5
        self.assertEqual(self.post_ov({"tag": "mcp"})[0], 429)
        self.used.update(link=0, all=30)
        self.assertEqual(self.post_ov({"tag": "mcp"})[0], 429)
        self.assertEqual(self.calls, [])

    def test_bad_tags_and_wrong_tabs(self):
        for bad in ("", "x" * 30, "a;b", "A B", "../x"):
            self.assertEqual(self.post_ov({"tag": bad})[0], 400, bad)
        self.assertEqual(self.post_ov({"tag": "mcp"}, link={"id": "L", "tabs": ["bands"]})[0], 403)
        self.assertEqual(self.post_ov({"tag": "mcp"}, link={"id": "L", "tabs": ["topic"]})[0], 200)


class Tabs(unittest.TestCase):
    def test_every_tab_the_sharing_picker_offers_is_accepted(self):
        for t in ("today", "start", "policy", "field", "timeline", "trends", "bands"):
            self.assertIn(t, share.TAB_NAMES)
            self.assertIn(t, share.TABS_OK)

    def test_restricted_link_reaches_each_new_tab_api_and_not_others(self):
        for tab, api in (("today", "today"), ("trends", "trends"), ("timeline", "timeline"), ("bands", "bands")):
            self.assertTrue(share.link_allows({"tabs": [tab]}, api), tab)
        self.assertFalse(share.link_allows({"tabs": ["trends"]}, "bands"))

    def test_paid_actions_are_post_only(self):
        for name in ("explain", "topic_overview"):
            self.assertNotIn(name, share.PUBLIC_API)


if __name__ == "__main__":
    unittest.main()
