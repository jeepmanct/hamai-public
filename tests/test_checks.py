import json
import sqlite3
import time
import unittest

import check
import history
import predictions

NOW = int(time.time())
DAY = 86400


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE items (id INTEGER PRIMARY KEY, url TEXT, title TEXT, source TEXT DEFAULT 'S', published INTEGER, summary TEXT DEFAULT '', snippet TEXT DEFAULT '',
        importance INTEGER DEFAULT 4, level INTEGER DEFAULT 2, tags TEXT DEFAULT '[]', enriched INTEGER DEFAULT 2, group_id INTEGER, saved INTEGER DEFAULT 0,
        read INTEGER DEFAULT 0, status TEXT DEFAULT '');
    CREATE TABLE notes (id INTEGER PRIMARY KEY, item_id INTEGER, ts INTEGER DEFAULT 0, quote TEXT DEFAULT '', note TEXT DEFAULT '');
    CREATE TABLE feedback (item_id INTEGER PRIMARY KEY, vote INTEGER, ts INTEGER);
    CREATE TABLE glossary (term TEXT PRIMARY KEY, definition TEXT, added INTEGER DEFAULT 0, category TEXT DEFAULT '');
    CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE lessons (day TEXT PRIMARY KEY, term TEXT, text TEXT);
    CREATE VIRTUAL TABLE items_fts USING fts5(title, summary, snippet, tags, content='items', content_rowid='id');
    """)
    return con


def add(con, i, title="T", source="S", age=0, group=None, **kw):
    con.execute("INSERT INTO items(id,url,title,source,published,summary,group_id,importance,status) VALUES(?,?,?,?,?,?,?,?,?)",
                (i, f"https://{source.lower().replace(' ', '')}.com/{i}", title, source, NOW - int(age * DAY), kw.get("summary", "sum text"), group, kw.get("imp", 4), kw.get("status", "")))
    con.execute("INSERT INTO items_fts(rowid,title,summary,snippet,tags) VALUES(?,?,?,?,'')", (i, title, kw.get("summary", "sum text"), ""))


class Verify(unittest.TestCase):
    def setUp(self):
        self.con = mem()
        add(self.con, 1, "Lab X ships Model Y", "Rumor Daily", status="rumor", summary="Lab X will launch Model Y next week, sources say.")
        self.calls = 0

    def web(self, s, u):
        self.calls += 1
        return ('{"verdict": "confirmed", "summary": "Two outlets and the lab blog agree.", "evidence": [{"outlet": "Lab blog", "point": "announced"}, {"bad": 1}]}',
                ["https://rumordaily.com/1", "https://lab.com/blog", "https://lab.com/blog", "https://news.com/a", "ftp://x"], 3)

    def test_verdict_cached_and_own_page_not_counted_as_confirmation(self):
        a = check.verify(self.con, 1, ask_web=self.web, now=NOW)
        self.assertEqual((a["verdict"], a["cached"], a["searches"]), ("confirmed", False, 3))
        self.assertEqual([s["host"] for s in a["sources"]], ["lab.com", "news.com"])     # own site, duplicates and non-http dropped
        self.assertEqual(len(a["evidence"]), 1)
        b = check.verify(self.con, 1, ask_web=self.web, now=NOW + 60)
        self.assertEqual((b["cached"], self.calls), (True, 1))
        self.assertTrue(check.fresh(self.con, 1, NOW + 60))
        self.assertFalse(check.fresh(self.con, 1, NOW + 7 * 3600))
        check.verify(self.con, 1, ask_web=self.web, now=NOW + 7 * 3600)                  # stale: asks again
        check.verify(self.con, 1, ask_web=self.web, force=True, now=NOW + 7 * 3600 + 5)  # forced: asks again
        self.assertEqual(self.calls, 3)

    def test_odd_verdict_becomes_unconfirmed_and_garbage_raises(self):
        odd = lambda s, u: ('{"verdict": "totally true!", "summary": "meh"}', [], 1)
        self.assertEqual(check.verify(self.con, 1, ask_web=odd)["verdict"], "unconfirmed")
        with self.assertRaises(ValueError):
            check.verify(self.con, 1, ask_web=lambda s, u: ("no json here", [], 0), force=True)
        with self.assertRaises(ValueError):
            check.verify(self.con, 99, ask_web=odd)


class Coverage(unittest.TestCase):
    def setUp(self):
        self.con = mem()
        add(self.con, 1, "Chipmaker posts record sales", "Outlet A", age=0.5, summary="Sales rose 40% to $9bn.")
        add(self.con, 2, "Chipmaker sales jump", "Outlet B", age=0.4, group=1, summary="Sales up 38% on demand.")
        add(self.con, 3, "Chipmaker earnings", "Outlet C", age=0.3, group=1, summary="Record quarter; CEO warns on exports.")
        add(self.con, 4, "Lonely story", "Outlet A", age=1)

    def fake(self, s, u):
        return {"agreed": "Sales hit a record.", "differences": [
            {"point": "growth rate", "versions": [{"source": "Outlet A", "says": "40%"}, {"source": "Outlet B", "says": "38%"}, {"source": "Nobody", "says": "x"}]},
            {"point": "one-sided", "versions": [{"source": "Outlet A", "says": "x"}]}],
            "only": [{"source": "Outlet C", "detail": "CEO warns on exports"}, {"source": "Ghost", "detail": "invented"}]}

    def test_first_is_by_timestamp_and_made_up_outlets_are_dropped(self):
        c = check.coverage(self.con, 2, ask_json=self.fake, now=NOW)
        self.assertEqual(c["first"]["source"], "Outlet A")
        self.assertEqual(c["outlets"], 3)
        self.assertEqual(len(c["differences"]), 1)                                   # the one-outlet "difference" is not a difference
        self.assertEqual([v["source"] for v in c["differences"][0]["versions"]], ["Outlet A", "Outlet B"])
        self.assertEqual(c["only"], [{"source": "Outlet C", "detail": "CEO warns on exports"}])
        self.assertEqual(c["first"]["lead_min"], 144)                               # A (0.5 days old) was 0.1 day ahead of B

    def test_cached_until_a_new_outlet_joins(self):
        calls = []
        f = lambda s, u: calls.append(1) or self.fake(s, u)
        check.coverage(self.con, 1, ask_json=f)
        self.assertTrue(check.coverage(self.con, 3, ask_json=f)["cached"])           # same group from any member
        add(self.con, 5, "More", "Outlet D", age=0.1, group=1)
        self.assertFalse(check.coverage(self.con, 1, ask_json=f)["cached"])
        self.assertEqual(len(calls), 2)

    def test_needs_two_outlets(self):
        with self.assertRaises(ValueError):
            check.coverage(self.con, 4, ask_json=self.fake)


class Predictions(unittest.TestCase):
    def setUp(self):
        self.con = mem()
        add(self.con, 1, "CEO: AGI by 2027", "News", age=0.2, summary="The CEO said AGI arrives by 2027.")
        add(self.con, 2, "Vague hype", "News", age=0.2)
        add(self.con, 3, "Past claim", "News", age=0.2)
        add(self.con, 4, "Low importance", "News", age=0.2, imp=2)

    def test_due_end(self):
        self.assertEqual(predictions.due_end("2027"), "2027-12-31")
        self.assertEqual(predictions.due_end("2028-02"), "2028-02-29")
        self.assertEqual(predictions.due_end("2027-06-15"), "2027-06-15")
        for bad in ("", "soon", "2027-13", "2027-02-31", "27"):
            self.assertEqual(predictions.due_end(bad), "")

    def test_extract_keeps_only_valid_dated_claims_and_never_rescans(self):
        seen = []

        def fake(s, u):
            seen.append(u)
            return {"predictions": [
                {"id": 1, "who": "Some CEO", "claim": "AGI will arrive", "due": "2027"},
                {"id": 1, "who": "Some CEO", "claim": "AGI will arrive", "due": "2027"},          # duplicate
                {"id": 2, "who": "", "claim": "AI will change everything soon", "due": "2027"},   # no speaker
                {"id": 3, "who": "Old", "claim": "Something that already happened", "due": "2020"},  # due before the story
                {"id": 99, "who": "Ghost", "claim": "not in this batch at all", "due": "2027"},
                {"id": 2, "who": "X", "claim": "no timeframe given here", "due": "someday"}]}
        self.assertEqual(predictions.extract(self.con, ask_json=fake, now=NOW), 1)
        self.assertNotIn("Low importance", seen[0])
        self.assertEqual(predictions.extract(self.con, ask_json=fake, now=NOW), 0)               # everything already scanned
        self.assertEqual(len(seen), 1)

    def test_failed_call_leaves_stories_to_retry(self):
        def boom(s, u):
            raise RuntimeError("down")
        with self.assertRaises(RuntimeError):
            predictions.extract(self.con, ask_json=boom, now=NOW)
        self.assertEqual(self.con.execute("SELECT count(*) FROM pred_scanned").fetchone()[0], 0)

    def _seed(self):
        for who, due, st in (("A", "2020-01", "open"), ("B", "2099", "open"), ("C", "2020-06", "hit"), ("C", "2020-07", "miss"), ("D", "2020-08", "dismissed")):
            self.con.execute("INSERT INTO predictions(item_id,who,claim,due,made,status,ts) VALUES(1,?,?,?,?,?,?)", (who, f"claim by {who} long enough", due, NOW - 900 * DAY, st, NOW))

    def test_listing_derives_overdue_and_builds_scoreboard(self):
        predictions.ensure(self.con)
        self._seed()
        d = predictions.listing(self.con, NOW)
        self.assertEqual([x["who"] for x in d["overdue"]], ["A"])
        self.assertEqual([x["who"] for x in d["open"]], ["B"])
        self.assertEqual(len(d["resolved"]), 2)
        self.assertEqual(d["board"], [{"who": "C", "hit": 1, "miss": 1}])
        self.assertNotIn("D", [x["who"] for x in d["overdue"] + d["open"] + d["resolved"]])

    def test_resolve_records_verdict_and_manual_call_wins(self):
        predictions.ensure(self.con)
        self._seed()
        web = lambda s, u: ('{"outcome": "did_not_happen", "note": "It did not."}', [], 1)
        self.assertEqual(predictions.resolve(self.con, ask_web=web, now=NOW), 1)             # only A is overdue and open
        r = self.con.execute("SELECT status, auto, note FROM predictions WHERE who='A'").fetchone()
        self.assertEqual((r["status"], r["auto"]), ("miss", 1))
        pid = self.con.execute("SELECT id FROM predictions WHERE who='A'").fetchone()[0]
        predictions.set_status(self.con, pid, "hit", NOW)
        self.assertEqual(tuple(self.con.execute("SELECT status, auto FROM predictions WHERE id=?", (pid,)).fetchone()), ("hit", 0))
        with self.assertRaises(ValueError):
            predictions.set_status(self.con, pid, "banana")

    def test_unclear_answer_stays_open_and_is_not_rechecked_for_two_weeks(self):
        predictions.ensure(self.con)
        self._seed()
        calls = []
        web = lambda s, u: calls.append(1) or ('{"outcome": "unclear", "note": "no evidence"}', [], 1)
        self.assertEqual(predictions.resolve(self.con, ask_web=web, now=NOW), 0)
        self.assertEqual(predictions.resolve(self.con, ask_web=web, now=NOW + 3 * DAY), 0)
        self.assertEqual(len(calls), 1)
        predictions.resolve(self.con, ask_web=web, now=NOW + 15 * DAY)
        self.assertEqual(len(calls), 2)


class Feedback(unittest.TestCase):
    def test_verify_and_coverage_feedback_need_a_result_first_and_can_be_changed_or_cleared(self):
        con = mem()
        add(con, 1, "Head", "A", age=1)
        add(con, 2, "Copy", "B", age=1, group=1)
        with self.assertRaises(ValueError):
            check.set_feedback(con, "verify", 1, True)
        with self.assertRaises(ValueError):
            check.set_feedback(con, "coverage", 1, True)
        check.verify(con, 1, ask_web=lambda s, u: ('{"verdict":"confirmed","summary":"ok"}', [], 1), now=NOW)
        self.assertEqual(check.set_feedback(con, "verify", 1, True), 1)
        self.assertEqual(check.feedback_of(con, "verify", 1), 1)
        self.assertEqual(check.set_feedback(con, "verify", 1, False), 0)
        check.coverage(con, 1, ask_json=lambda s, u: {"agreed": "same news", "differences": [], "only": []}, now=NOW)
        self.assertEqual(check.set_feedback(con, "coverage", 2, False), 0)                  # any story in the group
        self.assertEqual(check.feedback_of(con, "coverage", 1), 0)
        st = check.feedback_stats(con)
        self.assertEqual((st["verify"]["down"], st["coverage"]["down"], st["verify"]["up"]), (1, 1, 0))
        self.assertIsNone(check.set_feedback(con, "verify", 1, None))
        self.assertIsNone(check.feedback_of(con, "verify", 1))
        with self.assertRaises(ValueError):
            check.set_feedback(con, "nonsense", 1, True)

    def test_overriding_or_confirming_an_automatic_forecast_check_is_recorded(self):
        con = mem()
        add(con, 1, "S")
        predictions.ensure(con)
        ins = lambda st, auto: con.execute("INSERT INTO predictions(item_id,who,claim,due,made,status,auto,ts) VALUES(1,'W','a claim long enough','2020',?,?,?,?)", (NOW, st, auto, NOW)).lastrowid
        a, b, c = ins("hit", 1), ins("miss", 1), ins("hit", 0)
        predictions.set_status(con, a, "hit")        # agreed with the automatic hit
        predictions.set_status(con, b, "hit")        # overrode an automatic miss
        predictions.set_status(con, c, "miss")       # a forecast the check never ruled on: not a data point
        predictions.set_status(con, a, "miss")       # a second ruling by you is no longer about the automatic check (auto flag cleared)
        self.assertEqual(predictions.autocheck_stats(con), {"confirmed": 1, "overridden": 1, "n": 2})


class History(unittest.TestCase):
    def setUp(self):
        import signals
        self.con = mem()
        add(self.con, 1, "Retrieval tricks for RAG", "Blog", age=5)
        add(self.con, 2, "Chip supply news", "News", age=3)
        add(self.con, 3, "Never opened", "News", age=1)
        signals.ensure(self.con)
        ins = lambda i, kind, ts, val=0: self.con.execute("INSERT INTO signals(item_id,ts,kind,val) VALUES(?,?,?,?)", (i, ts, kind, val))
        ins(1, "open", NOW - 3 * DAY)
        ins(1, "dwell", NOW - 3 * DAY, 240)
        ins(1, "open", NOW - 2 * DAY)
        ins(2, "open", NOW - 1 * DAY)
        ins(2, "shown", NOW - 1 * DAY)

    def test_lists_opened_stories_newest_first_with_counts(self):
        h = history.history(self.con, now=NOW)
        self.assertEqual([i["id"] for i in h["items"]], [2, 1])
        one = h["items"][1]
        self.assertEqual((one["opens"], one["minutes"]), (2, 4))

    def test_keyword_search_and_window(self):
        self.assertEqual([i["id"] for i in history.history(self.con, "retrieval", now=NOW)["items"]], [1])
        self.assertEqual(history.history(self.con, "retrieval", now=NOW)["mode"], "words")
        self.assertEqual([i["id"] for i in history.history(self.con, days=1, now=NOW)["items"]], [2])   # only the last day
        import sys
        import types
        from unittest import mock
        fake = types.SimpleNamespace(rank=lambda con, q, ids, n: [(2, 0.9)])                   # keyword miss -> by meaning (no embedding worker in tests)
        with mock.patch.dict(sys.modules, {"semantic": fake}):
            h = history.history(self.con, "zzzzqq", now=NOW)
        self.assertEqual(([i["id"] for i in h["items"]], h["mode"]), ([2], "meaning"))
        broken = types.SimpleNamespace(rank=lambda *a: (_ for _ in ()).throw(RuntimeError("no worker")))
        with mock.patch.dict(sys.modules, {"semantic": broken}):
            self.assertEqual(history.history(self.con, "zzzzqq", now=NOW)["items"], [])


if __name__ == "__main__":
    unittest.main()
