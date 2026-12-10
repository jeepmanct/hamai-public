import sqlite3
import time
import unittest

import discover
import finder_roi
import outcomes
import triage

NOW = 2_000_000_000
DAY = 86400


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE discoveries (id INTEGER PRIMARY KEY, kind TEXT, key TEXT, name TEXT, url TEXT, blurb TEXT, evidence TEXT, extra TEXT, score INTEGER, status TEXT DEFAULT 'new', ts INTEGER);
        CREATE TABLE follows (term TEXT PRIMARY KEY, added INTEGER NOT NULL);
        CREATE TABLE trial_follows (term TEXT PRIMARY KEY, since INTEGER NOT NULL, disc_id INTEGER);
        CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT, tags TEXT DEFAULT '[]', importance INTEGER, enriched INTEGER DEFAULT 2, fetched INTEGER, source TEXT DEFAULT 'S',
                            saved INTEGER DEFAULT 0, read INTEGER DEFAULT 0);
        CREATE TABLE feedback (item_id INTEGER, vote INTEGER, ts INTEGER);
        CREATE TABLE clicks (item_id INTEGER, day TEXT, n INTEGER);
        CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE triage_decisions (id INTEGER, ts INTEGER, decision TEXT, why TEXT);
        CREATE TABLE discover_feedback (id INTEGER, ts INTEGER, action TEXT, kind TEXT, name TEXT, blurb TEXT, score INTEGER);
        CREATE TABLE sources (name TEXT PRIMARY KEY, kind TEXT, tune TEXT DEFAULT '', tune_lock INTEGER DEFAULT 0);""")
    return con


def disc(con, did, kind, name, status="accepted", extra='{"src": "npm"}', key=None, ts=NOW - 5 * DAY):
    con.execute("INSERT INTO discoveries(id, kind, key, name, url, extra, status, ts) VALUES(?,?,?,?,?,?,?,?)", (did, kind, key or f"npm:{name}", name, "https://x.example", extra, status, ts))


class TrialAccept(unittest.TestCase):
    def test_a_triage_accept_is_a_trial_not_a_follow(self):
        con = mem()
        disc(con, 1, "agent", "someone/cool-tool", status="new")
        discover.accept(con, 1, trial=True)
        self.assertEqual(con.execute("SELECT count(*) FROM follows").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT term, disc_id FROM trial_follows").fetchone()[:], ("cool-tool", 1))
        self.assertEqual(con.execute("SELECT status FROM discoveries").fetchone()[0], "accepted")

    def test_your_own_accept_is_a_real_follow_and_an_existing_follow_is_not_trialled(self):
        con = mem()
        disc(con, 1, "agent", "someone/cool-tool", status="new")
        disc(con, 2, "agent", "other/known-thing", status="new")
        con.execute("INSERT INTO follows VALUES('known-thing', 1)")
        discover.accept(con, 1)                                          # you
        discover.accept(con, 2, trial=True)                              # triage, but you already follow it
        self.assertEqual({r[0] for r in con.execute("SELECT term FROM follows")}, {"cool-tool", "known-thing"})
        self.assertEqual(con.execute("SELECT count(*) FROM trial_follows").fetchone()[0], 0)

    def test_generic_names_create_nothing(self):
        con = mem()
        disc(con, 1, "agent", "ham", status="new")
        discover.accept(con, 1, trial=True)
        self.assertEqual(con.execute("SELECT count(*) FROM trial_follows").fetchone()[0] + con.execute("SELECT count(*) FROM follows").fetchone()[0], 0)


class Settle(unittest.TestCase):
    def trial(self, con, term="cool-tool", age=10):
        con.execute("INSERT INTO trial_follows VALUES(?,?,1)", (term, NOW - age * DAY))
        con.execute("INSERT INTO meta VALUES('rubric_since', ?)", (NOW - 30 * DAY,))

    def story(self, con, i, title, imp=3, fetched=None, **kw):
        con.execute("INSERT INTO items(id, title, importance, fetched) VALUES(?,?,?,?)", (i, title, imp, fetched or NOW - DAY))
        for k, v in kw.items():
            con.execute(f"UPDATE items SET {k}=? WHERE id=?", (v, i))

    def test_a_big_story_promotes_it_to_a_real_follow(self):
        con = mem()
        self.trial(con)
        self.story(con, 1, "Cool-Tool 2.0 ships and everyone is talking", imp=4)
        res = outcomes.settle_trials(con, NOW)
        self.assertEqual([(t, v) for t, v, _ in res], [("cool-tool", "promoted")])
        self.assertEqual(con.execute("SELECT term FROM follows").fetchone()[0], "cool-tool")
        self.assertEqual(con.execute("SELECT count(*) FROM trial_follows").fetchone()[0], 0)

    def test_your_engagement_also_promotes_it(self):
        con = mem()
        self.trial(con)
        self.story(con, 1, "A small note about cool-tool", imp=2, saved=1)
        self.assertEqual(outcomes.settle_trials(con, NOW)[0][1], "promoted")

    def test_unused_for_21_days_is_dropped_and_younger_ones_keep_waiting(self):
        con = mem()
        self.trial(con, "idle-one", age=22)
        con.execute("INSERT INTO trial_follows VALUES('young-one', ?, 2)", (NOW - 5 * DAY,))
        self.story(con, 1, "cool-tool mention nobody cares about", imp=2)
        res = {t: v for t, v, _ in outcomes.settle_trials(con, NOW)}
        self.assertEqual(res, {"idle-one": "dropped", "young-one": "trial"})
        self.assertEqual([r[0] for r in con.execute("SELECT term FROM trial_follows")], ["young-one"])
        self.assertEqual(con.execute("SELECT count(*) FROM follows").fetchone()[0], 0)

    def test_stories_before_the_trial_or_on_the_old_scale_do_not_count(self):
        con = mem()
        self.trial(con, age=10)
        self.story(con, 1, "cool-tool big news from before the trial", imp=5, fetched=NOW - 20 * DAY)      # before it started
        con.execute("UPDATE meta SET v=? WHERE k='rubric_since'", (NOW,))                                      # a rubric change just reset the scale
        self.story(con, 2, "cool-tool big news on the old scale", imp=5)
        self.assertEqual(outcomes.settle_trials(con, NOW)[0][1], "trial")


class WeeklyCap(unittest.TestCase):
    def test_cap_counts_what_triage_accepted_in_seven_days(self):
        con = mem()
        now = int(time.time())
        self.assertEqual(triage.accepts_left(con, now), triage.MAX_ACCEPT)
        for i in range(4):
            con.execute("INSERT INTO triage_decisions VALUES(?,?, 'accept', '')", (i, now - DAY))
        con.execute("INSERT INTO triage_decisions VALUES(90, ?, 'accept', '')", (now - 8 * DAY,))        # last week: no longer counts
        con.execute("INSERT INTO triage_decisions VALUES(91, ?, 'dismiss', '')", (now - DAY,))           # dismissals are not accepts
        self.assertEqual(triage.accepts_left(con, now), triage.MAX_ACCEPT - 4)
        for i in range(triage.MAX_ACCEPT):
            con.execute("INSERT INTO triage_decisions VALUES(?,?, 'accept', '')", (100 + i, now))
        self.assertEqual(triage.accepts_left(con, now), 0)


class Credit(unittest.TestCase):
    def world(self):
        con = mem()
        disc(con, 1, "agent", "a/good-one")        # triage accepted, follow later promoted
        disc(con, 2, "agent", "a/bad-one")         # triage accepted, trial dropped
        disc(con, 3, "agent", "a/trying-one")      # triage accepted, still on trial
        disc(con, 4, "agent", "a/mine")            # you accepted
        disc(con, 5, "agent", "a/refused", status="dismissed")
        disc(con, 6, "agent", "a/both")            # triage accepted and you accepted too: yours
        for i in (1, 2, 3, 6):
            con.execute("INSERT INTO triage_decisions VALUES(?,?, 'accept', '')", (i, NOW - DAY))
        con.execute("INSERT INTO discover_feedback VALUES(6, ?, 'accept', 'agent', 'a/both', '', 7)", (NOW - DAY,))
        outcomes.ensure(con)
        for kind, name, v in (("follow", "good-one", "active"), ("trial", "bad-one", "dropped"), ("trial", "trying-one", "trial")):
            con.execute("INSERT INTO outcomes VALUES(?,?,?,?,0,0,0,0,?, '', 0)", (kind, name, NOW, NOW - DAY, v))
        return con

    def test_triage_accepts_count_only_once_they_prove_themselves(self):
        d = finder_roi.stats(self.world(), NOW)[("agent", "npm")]
        self.assertEqual((d["accepted"], d["dismissed"], d["on_trial"], d["found"]), (3, 2, 1, 6))     # good-one, mine, both | bad-one, refused | trying-one
        self.assertAlmostEqual(d["rate"], 3 / 5)

    def test_without_attribution_tables_nothing_changes(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.execute("CREATE TABLE discoveries (id INTEGER PRIMARY KEY, kind TEXT, key TEXT, extra TEXT, status TEXT, ts INTEGER)")
        con.execute("INSERT INTO discoveries VALUES(1,'agent','npm:a','{\"src\": \"npm\"}','accepted',?)", (NOW - DAY,))
        d = finder_roi.stats(con, NOW)[("agent", "npm")]
        self.assertEqual((d["accepted"], d["on_trial"]), (1, 0))


if __name__ == "__main__":
    unittest.main()
