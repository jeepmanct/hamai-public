"""Viewer suggestions and reading mode on share links."""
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
        try:
            self.sent = (code, json.loads(body))
        except ValueError:
            self.sent = (code, body)


def link(tabs=None, lid="A"):
    return {"id": lid, "name": "Dan", "tabs": tabs or []}


class Suggest(unittest.TestCase):
    def setUp(self):
        share._hits.clear()
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for name, val in (("SUGGEST_FILE", Path(d.name) / "sug.jsonl"), ("cfg", lambda: {})):
            p = mock.patch.object(share, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.pushes = []
        import types
        fake = types.SimpleNamespace(notify=lambda cfg, key, title, msg, con, tags=None: self.pushes.append((key, title, msg)))
        p = mock.patch.dict("sys.modules", {"watch": fake})
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(share.db, "connect", return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def post(self, text, lk=None):
        h = Fake()
        share.suggest_post(h, lk or link(), {"text": text}, "9.9.9.9")
        return h.sent

    def test_stored_pushed_and_listed_for_the_owner(self):
        self.assertEqual(self.post("Please add the Latent Space podcast")[0], 200)
        got = share.suggestions()
        self.assertEqual((len(got), got[0]["name"], got[0]["text"]), (1, "Dan", "Please add the Latent Space podcast"))
        self.assertEqual(self.pushes[0][0], "sug:" + got[0]["id"])

    def test_text_is_trimmed_and_control_characters_removed(self):
        self.post("  hello\x00 there\x07 friend  " + "x" * 500)
        t = share.suggestions()[0]["text"]
        self.assertTrue(t.startswith("hello there friend") and len(t) == share.SUGGEST_MAX_CHARS)

    def test_too_short_is_refused(self):
        self.assertEqual(self.post("hi")[0], 400)

    def test_per_link_daily_cap_and_duplicates(self):
        for i in range(3):
            self.assertEqual(self.post(f"suggestion number {i}")[0], 200)
        self.assertEqual(self.post("one more please")[0], 429)
        self.assertEqual(self.post("suggestion number 1")[0], 429)         # cap is checked first
        share._hits.clear()    # (the per-address hourly limit is a separate rule)
        self.assertEqual(self.post("something else", link(lid="B"))[0], 200)   # another link is unaffected

    def test_restricted_link_without_the_tab(self):
        self.assertEqual(self.post("a real suggestion", link(["news"]))[0], 403)
        self.assertEqual(self.post("a real suggestion", link(["suggest"]))[0], 200)

    def test_done_removes_only_that_one(self):
        self.post("first suggestion here")
        self.post("second suggestion here")
        first = [r for r in share.suggestions() if r["text"].startswith("first")][0]
        share.suggest_done(first["id"])
        self.assertEqual([r["text"] for r in share.suggestions()], ["second suggestion here"])

    def test_html_in_a_suggestion_is_kept_as_text(self):
        self.post("<script>alert(1)</script> add this feed")
        self.assertIn("<script>", share.suggestions()[0]["text"])   # stored as typed; the owner page escapes it (esc())


class Reader(unittest.TestCase):
    def setUp(self):
        share._hits.clear()
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        self.con.execute("CREATE TABLE articles (item_id INTEGER PRIMARY KEY)")
        self.con.execute("INSERT INTO items VALUES (1),(2)")
        self.con.execute("INSERT INTO articles VALUES (1)")
        self.calls = []
        share._handlers["_reader"] = lambda i: self.calls.append(i) or {"id": i, "ok": True, "blocks": [], "notes": [{"quote": "owner secret"}]}
        self.used = {"link": 0, "all": 0}
        for name, val in (("used_today", lambda lid, f: self.used["link"]), ("used_all_today", lambda f: self.used["all"]),
                          ("bump", lambda *a: None), ("cfg", lambda: {})):
            p = mock.patch.object(share, name, val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(share.db, "connect", return_value=self.con)
        p.start()
        self.addCleanup(p.stop)

    def get(self, iid, lk=None):
        h = Fake()
        share.reader_get(h, lk or link(), {"id": [str(iid)]}, "9.9.9.9")
        return h.sent

    def test_owner_notes_never_reach_a_viewer(self):
        code, d = self.get(1)
        self.assertEqual((code, d["notes"]), (200, []))

    def test_cached_page_is_free_even_at_the_cap(self):
        self.used["link"] = 99
        self.assertEqual(self.get(1)[0], 200)

    def test_new_page_is_capped_per_link_and_overall(self):
        self.used["link"] = 15
        self.assertEqual(self.get(2)[0], 429)
        self.used.update(link=0, all=60)
        self.assertEqual(self.get(2)[0], 429)
        self.assertEqual(self.calls, [])

    def test_unknown_story_and_bad_id(self):
        self.assertEqual(self.get(99)[0], 404)
        self.assertEqual(self.get("x")[0], 400)

    def test_link_without_story_tabs_gets_404(self):
        self.assertEqual(self.get(1, link(["bands"]))[0], 404)


class Tabs(unittest.TestCase):
    def test_suggest_tab_is_grantable_and_counted(self):
        self.assertIn("suggest", share.TAB_NAMES)
        self.assertIn("suggest", share.TABS_OK)


if __name__ == "__main__":
    unittest.main()


class Controls(unittest.TestCase):
    def setUp(self):
        share._hits.clear()
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for name, val in (("CONTROLS_FILE", Path(d.name) / "c.json"), ("VISITS_FILE", Path(d.name) / "v.json"), ("LINKS_FILE", Path(d.name) / "l.json"),
                          ("STATE_FILE", Path(d.name) / "s.json")):
            p = mock.patch.object(share, name, val)
            p.start()
            self.addCleanup(p.stop)
        share._blocked.clear()

    def test_pause_switch_round_trips(self):
        self.assertFalse(share.ai_paused())
        share.set_ai_paused(True)
        self.assertTrue(share.ai_paused())
        self.assertTrue(share.controls()["since"] > 0)
        share.set_ai_paused(False)
        self.assertFalse(share.ai_paused())

    def test_paused_gate_refuses_every_paid_kind_without_counting(self):
        share.set_ai_paused(True)
        h = Fake()
        h.ip = lambda: "1.2.3.4"
        h.path = "/hub/s/tok/api/explain"
        with mock.patch.object(share, "bump") as bump:
            refused = share.paid_gate(h, {"id": "A"}, "1.2.3.4", "explain", "explanations", 10, 60)
        self.assertTrue(refused)
        self.assertEqual(h.sent[0], 429)
        bump.assert_not_called()

    def test_blocked_summary_counts_429s_and_hides_the_token(self):
        h = Fake()
        h.ip = lambda: "9.9.9.9"
        h.path = "/hub/s/SECRETTOKEN123456/api/ask"
        share._post_json(h, 429, {"error": "x"})
        share._post_json(h, 200, {"ok": True})
        b = share.blocked_summary()
        self.assertEqual((b["count"], b["ips"], b["paths"]), (1, [("9.9.9.9", 1)], [("/api/ask", 1)]))
        self.assertNotIn("SECRET", json.dumps(b))

    def test_spend_estimate_uses_counts_times_average_cost(self):
        share._write(share.VISITS_FILE, {"A": {"total": 1, "last": 0, "days": {}, "asks": {"2026-11-10": 2}, "explains": {"2026-11-10": 5}, "readers": {"2026-11-10": 9}}})
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE usage (purpose TEXT, ts REAL, cost_usd REAL)")
        for _ in range(4):
            con.execute("INSERT INTO usage VALUES('explain', ?, 0.01)", (share.time.time(),))
        out = share.spend_estimate(con)["links"]["A"]
        self.assertEqual((out["asks"], out["explains"], out["readers"]), (2, 5, 9))
        self.assertAlmostEqual(out["est"], 2 * 0.01 + 5 * 0.01, places=3)    # asks fall back to $0.01 each, explains use the measured $0.01

    def test_extend_moves_the_end_date_and_refuses_open_ended_links(self):
        share._write(share.LINKS_FILE, {"links": [{"id": "A", "name": "Dan", "token": "t", "expires": int(share.time.time()) + 86400},
                                                  {"id": "B", "name": "Open", "token": "u", "expires": 0}]})
        before = share.links()[0]["expires"]
        self.assertEqual(share.extend_link("A", 30), before + 30 * 86400)
        with self.assertRaises(ValueError):
            share.extend_link("B", 30)
        with self.assertRaises(ValueError):
            share.extend_link("nope", 30)

    def test_extend_an_ended_link_starts_from_now(self):
        past = int(share.time.time()) - 5 * 86400
        share._write(share.LINKS_FILE, {"links": [{"id": "A", "name": "Dan", "token": "t", "expires": past}]})
        new = share.extend_link("A", 10)
        self.assertGreater(new, share.time.time() + 9 * 86400)


class WatchExpiry(unittest.TestCase):
    def test_expiry_and_suggestion_pushes_have_their_own_kinds(self):
        import notifier
        import watch
        kinds = dict(watch.KIND_BY_KEY)
        self.assertEqual((kinds["exp:"], kinds["sug:"]), ("expiry", "suggest"))
        self.assertIn("expiry", notifier.TYPES)


class IdleLinks(Controls):
    def test_idle_counts_never_opened_links_from_their_creation_and_opened_ones_from_their_last_visit(self):
        now = int(share.time.time())
        share._write(share.LINKS_FILE, {"links": [
            {"id": "A", "name": "Old never opened", "token": "a", "created": now - 40 * 86400},
            {"id": "B", "name": "Old but used lately", "token": "b", "created": now - 90 * 86400},
            {"id": "C", "name": "Used long ago", "token": "c", "created": now - 90 * 86400},
            {"id": "D", "name": "New", "token": "d", "created": now - 2 * 86400}]})
        share._write(share.VISITS_FILE, {"B": {"total": 3, "last": now - 3 * 86400, "days": {}}, "C": {"total": 1, "last": now - 45 * 86400, "days": {}}})
        got = {lid: idle for lid, _, idle in share.idle_links(30)}
        self.assertEqual(sorted(got), ["A", "C"])
        self.assertEqual(share.revoke_idle(30), ["Old never opened", "Used long ago"])
        self.assertEqual(sorted(l["id"] for l in share.links()), ["B", "D"])


class DigestPreview(unittest.TestCase):
    def setUp(self):
        import digest
        from email.message import EmailMessage
        self.digest = digest
        digest.PREVIEWS.clear()
        m = EmailMessage()
        m["Subject"] = "AI digest · Wednesday"
        m["To"] = "x"
        m.set_content("plain body")
        m.add_alternative("<p>On topics you follow</p>", subtype="html")
        self.msg = m
        self.sent = []
        for name, val in (("build", lambda cfg, weekly, sub=None, web=False, web_id=None: self.msg), ("send", lambda msg: self.sent.append(msg))):
            p = mock.patch.object(digest, name, val)
            p.start()
            self.addCleanup(p.stop)
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = mock.patch.object(share, "LINKS_FILE", Path(d.name) / "l.json")
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(share, "STATE_FILE", Path(d.name) / "s.json")
        p.start()
        self.addCleanup(p.stop)
        share._write(share.LINKS_FILE, {"links": [{"id": "A", "name": "Dan", "token": "t"}]})
        share.set_follow("A", "mcp", True)

    def test_goes_to_the_owner_only_with_a_preview_subject_and_reports_the_follow_section(self):
        rep = self.digest.preview({"recipients": ["me@example.com"]}, "A")
        self.assertEqual((rep["sent"], rep["to"], rep["follows"], rep["has_follow_section"]), (True, "me@example.com", 1, True))
        self.assertTrue(self.sent[0]["Subject"].startswith("[Preview as Dan] "))

    def test_rate_limited_to_five_an_hour_and_needs_a_recipient(self):
        for _ in range(5):
            self.digest.preview({"recipients": ["me@example.com"]}, "A")
        with self.assertRaises(PermissionError):
            self.digest.preview({"recipients": ["me@example.com"]}, "A")
        self.digest.PREVIEWS.clear()
        with self.assertRaises(ValueError):
            self.digest.preview({"recipients": []}, "A")

    def test_build_only_mode_sends_nothing(self):
        rep = self.digest.preview({"recipients": ["me@example.com"]}, "A", send_it=False)
        self.assertEqual((rep["sent"], self.sent), (False, []))
