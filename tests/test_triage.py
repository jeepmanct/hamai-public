import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import db
import discover
import outcomes
import triage


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE discoveries (id INTEGER PRIMARY KEY, kind TEXT, name TEXT, blurb TEXT, evidence TEXT, extra TEXT, score INTEGER, status TEXT DEFAULT 'new');
        CREATE TABLE discover_feedback (id INTEGER, ts INTEGER, action TEXT, kind TEXT, name TEXT, blurb TEXT, score INTEGER);
        CREATE TABLE triage_decisions (id INTEGER, ts INTEGER, decision TEXT, why TEXT);
    """)
    return con


def add(con, did, kind="source", name=None, blurb="a blurb", score=7):
    con.execute("INSERT INTO discoveries(id, kind, name, blurb, evidence, score) VALUES(?,?,?,?,?,?)", (did, kind, name or f"Name {did}", blurb, "ev", score))


def fb(con, did, action, ts=None, kind="source", name=None):
    con.execute("INSERT INTO discover_feedback VALUES(?,?,?,?,?,?,?)", (did, ts or int(time.time()), action, kind, name or f"Name {did}", "blurb", 5))


class TmpFiles(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.rules = Path(d.name) / "triage-rules.md"
        self.hist = Path(d.name) / "history.jsonl"
        self.proposed = Path(d.name) / "proposed.md"
        for target, val in (("RULES", self.rules), ("HISTORY", self.hist), ("PROPOSED", self.proposed)):
            p = mock.patch.object(triage, target, val)
            p.start()
            self.addCleanup(p.stop)


class Feedback(unittest.TestCase):
    def test_record_feedback_stores_the_discovery_fields(self):
        con = mem()
        add(con, 1, kind="model", name="Foo-7B", blurb="x" * 500, score=9)
        discover.record_feedback(con, 1, "accept")
        r = con.execute("SELECT * FROM discover_feedback").fetchone()
        self.assertEqual((r["id"], r["action"], r["kind"], r["name"], r["score"]), (1, "accept", "model", "Foo-7B", 9))
        self.assertEqual(len(r["blurb"]), 200)

    def test_record_feedback_ignores_unknown_ids(self):
        con = mem()
        discover.record_feedback(con, 999, "dismiss")
        self.assertEqual(con.execute("SELECT count(*) FROM discover_feedback").fetchone()[0], 0)


class Judge(TmpFiles):
    def run_judge(self, reply, rows=None, con=None):
        con = con or mem()
        rows = rows if rows is not None else [{"id": 1, "kind": "source", "name": "A", "blurb": "b", "evidence": "e", "score": 7},
                                              {"id": 2, "kind": "source", "name": "B", "blurb": "b", "evidence": "e", "score": 7}]
        with mock.patch.object(triage.llm, "ask", return_value=(reply, {})) as ask:
            return triage.judge(rows, con), ask

    def test_parses_verdicts_and_ignores_chatter(self):
        out, _ = self.run_judge('Sure! [{"id": 1, "decision": "KEEP", "why": "good"}, {"id": 2, "decision": "dismiss", "why": "spam"}] hope that helps')
        self.assertEqual(out, {1: ("keep", "good"), 2: ("dismiss", "spam")})

    def test_one_malformed_entry_only_costs_that_item(self):
        out, _ = self.run_judge('[{"id": "Name", "decision": "dismiss"}, {"id": 2, "decision": "dismiss", "why": "x"}, 5]')
        self.assertEqual(out, {2: ("dismiss", "x")})

    def test_unreadable_reply_gives_no_verdicts(self):
        self.assertEqual(self.run_judge("no json here")[0], {})
        self.assertEqual(self.run_judge("[{broken")[0], {})

    def test_rules_and_examples_reach_the_prompt(self):
        self.rules.write_text("- likes inference tooling\n")
        con = mem()
        add(con, 5)
        fb(con, 5, "accept", name="KeptThing")
        fb(con, 6, "dismiss", name="DroppedThing")
        _, ask = self.run_judge("[]", con=con)
        system = ask.call_args[0][0]
        self.assertIn("likes inference tooling", system)
        self.assertIn("KeptThing", system.split("Recently DISMISSED")[0])
        self.assertIn("DroppedThing", system.split("Recently DISMISSED")[1])

    def test_restore_clicks_are_not_shown_as_examples(self):
        con = mem()
        fb(con, 1, "restore", name="OnlyRestored")
        self.assertEqual(triage.examples(con), "")


def many_clicks(con, n, action="accept", start=1, age=100):
    for i in range(start, start + n):
        add(con, i)
        fb(con, i, action, ts=int(time.time()) - age + i)


def labelled_holdout(con, n, start=100):
    """n older owner decisions (half kept, half dropped) that a rewrite is tested on."""
    for i in range(start, start + n):
        add(con, i, name=f"H{i}")
        fb(con, i, "accept" if i % 2 == 0 else "dismiss", ts=1000 + i)


class Learn(TmpFiles):
    def many(self, con, n, action="accept", start=1):
        many_clicks(con, n, action, start)

    def test_too_few_clicks_changes_nothing(self):
        con = mem()
        self.many(con, triage.MIN_FEEDBACK - 1)
        with mock.patch.object(triage.llm, "ask") as ask:
            self.assertEqual(triage.learn(con), "")
        ask.assert_not_called()
        self.assertFalse(self.rules.exists())

    def test_rewrite_without_enough_holdout_waits_as_a_proposal(self):
        con = mem()
        self.rules.write_text("- old rule\n")
        self.many(con, triage.MIN_FEEDBACK, action="restore")
        con.execute("INSERT INTO triage_decisions VALUES(1, 1, 'dismiss', 'meh')")   # owner restored something triage dismissed
        con.execute("INSERT INTO triage_decisions VALUES(2, 1, 'accept', 'ok')")     # a restore of an accepted one is not an override
        reply = "Here you go:\n- keep inference tooling\n- dismiss pure hype\nnot a bullet"
        with mock.patch.object(triage.llm, "ask", return_value=(reply, {})) as ask:
            note = triage.learn(con)
        self.assertIn("did NOT apply", note)
        self.assertIn("only 0 labelled items", note)
        self.assertEqual(self.rules.read_text(), "- old rule\n")                      # live rules untouched
        self.assertEqual(self.proposed.read_text(), "- keep inference tooling\n- dismiss pure hype\n")
        h = json.loads(self.hist.read_text().splitlines()[-1])
        self.assertEqual((h["old"], h["clicks"], h["overrides"], h["applied"]), ("- old rule", triage.MIN_FEEDBACK, 1, False))
        self.assertIn("- old rule", ask.call_args[0][1])
        self.assertIn("OVERRIDE", ask.call_args[0][1])
        self.assertIsNotNone(con.execute("SELECT v FROM meta WHERE k='triage-learned'").fetchone())   # the clicks are used up either way

    def test_rewrite_that_passes_the_gate_is_applied(self):
        con = mem()
        self.rules.write_text("- old rule\n")
        self.many(con, triage.MIN_FEEDBACK)
        labelled_holdout(con, 10)
        con.execute("INSERT INTO meta VALUES('triage-learned', 5000)")     # the hold-out clicks predate the last update
        with mock.patch.object(triage.llm, "ask", return_value=("- new rule\n", {})), mock.patch.object(triage, "gate", return_value=(True, "ok")) as g:
            note = triage.learn(con)
        self.assertIn("rules updated", note)
        self.assertEqual(self.rules.read_text(), "- new rule\n")
        self.assertFalse(self.proposed.exists())
        self.assertTrue(json.loads(self.hist.read_text().splitlines()[-1])["applied"])
        self.assertEqual(g.call_args[0][3], {1, 2, 3, 4, 5})   # the clicks the rewrite was built from are kept out of the test

    def test_only_clicks_since_last_update_count(self):
        con = mem()
        self.many(con, triage.MIN_FEEDBACK)
        con.execute("INSERT INTO meta VALUES('triage-learned', ?)", (str(int(time.time()) + 10),))
        with mock.patch.object(triage.llm, "ask") as ask:
            self.assertEqual(triage.learn(con), "")
        ask.assert_not_called()

    def test_reply_without_bullets_leaves_rules_alone(self):
        con = mem()
        self.rules.write_text("- keep me\n")
        self.many(con, triage.MIN_FEEDBACK)
        with mock.patch.object(triage.llm, "ask", return_value=("Sorry, cannot.", {})):
            self.assertEqual(triage.learn(con), "")
        self.assertEqual(self.rules.read_text(), "- keep me\n")
        self.assertFalse(self.hist.exists())
        self.assertIsNone(con.execute("SELECT v FROM meta WHERE k='triage-learned'").fetchone())

    def test_outcomes_are_shown_to_the_rule_writer(self):
        con = mem()
        self.many(con, triage.MIN_FEEDBACK)
        outcomes.ensure(con)
        con.execute("INSERT INTO outcomes VALUES('source','Noisy Blog',1,1,9,1.9,0,0,'poor','9 stories, avg 1.9',1)")
        with mock.patch.object(triage.llm, "ask", return_value=("- x\n", {})) as ask:
            triage.learn(con)
        self.assertIn("HOW EARLIER ACCEPTS TURNED OUT", ask.call_args[0][1])
        self.assertIn("Noisy Blog", ask.call_args[0][1])


class Gate(TmpFiles):
    def fake_judge(self, dismiss_names):
        """A judge that dismisses exactly the items whose rules text says so: rules == a set of names to dismiss."""
        def judge(rows, con, rules=None, use_examples=True):
            self.assertFalse(use_examples)                      # the hold-out must never see the owner's examples
            gone = set((rules or "").split(","))
            return {r["id"]: ("dismiss" if r["name"] in gone else "keep", "") for r in rows}
        return judge

    def setUp(self):
        super().setUp()
        self.con = mem()
        labelled_holdout(self.con, 10)   # even ids kept, odd ids dropped: names H100..H109
        self.perfect = ",".join(f"H{i}" for i in range(100, 110) if i % 2)      # dismisses exactly the dropped ones
        self.hold = triage.holdout(self.con)

    def test_holdout_excludes_the_batch_and_skips_other_kinds(self):
        add(self.con, 300, kind="fix")
        fb(self.con, 300, "accept")
        ids = {r["id"] for r, _ in triage.holdout(self.con, exclude={100, 101})}
        self.assertNotIn(100, ids)
        self.assertNotIn(300, ids)
        self.assertEqual(len(ids), 8)

    def test_owner_click_beats_an_outcome_label(self):
        add(self.con, 400, name="Src")
        fb(self.con, 400, "accept")
        with mock.patch.object(outcomes, "labels", return_value={400: "drop", 401: "drop"}):
            add(self.con, 401, name="Other")
            lab = {r["id"]: l for r, l in triage.holdout(self.con)}
        self.assertEqual((lab[400], lab[401]), ("keep", "drop"))

    def test_better_rules_pass(self):
        with mock.patch.object(triage, "judge", self.fake_judge(None)):
            ok, why = triage.gate(self.con, "", self.perfect, set())
        self.assertTrue(ok, why)

    def test_rules_that_wrongly_dismiss_a_kept_item_fail_even_if_more_accurate(self):
        everything = self.perfect + ",H100"     # also dismisses a kept item
        with mock.patch.object(triage, "judge", self.fake_judge(None)):
            ok, why = triage.gate(self.con, self.perfect, everything, set())
        self.assertFalse(ok)
        self.assertIn("not better", why)

    def test_worse_rules_fail(self):
        with mock.patch.object(triage, "judge", self.fake_judge(None)):
            ok, _ = triage.gate(self.con, self.perfect, "", set())     # new rules dismiss nothing
        self.assertFalse(ok)

    def test_too_little_evidence_fails_without_calling_the_model(self):
        with mock.patch.object(triage, "judge") as j:
            ok, why = triage.gate(self.con, "", "x", {i for i in range(100, 108)})   # leaves 2 items
        self.assertFalse(ok)
        self.assertIn("need", why)
        j.assert_not_called()

    def test_candidate_rules_reach_the_judge_prompt_without_examples(self):
        with mock.patch.object(triage.llm, "ask", return_value=("[]", {})) as ask:
            triage.judge([{"id": 1, "kind": "source", "name": "A", "blurb": "b", "evidence": "e", "score": 7}], self.con, rules="- candidate rule", use_examples=False)
        self.assertIn("candidate rule", ask.call_args[0][0])
        self.assertNotIn("Recently KEPT", ask.call_args[0][0])


class Revert(TmpFiles):
    def history(self, age_days=5, new="- new", old="- old", applied=True):
        ts = int(time.time()) - age_days * 86400
        self.hist.write_text(json.dumps({"ts": ts, "old": old, "new": new, "applied": applied}) + "\n")
        self.rules.write_text(new + "\n")
        return ts

    def decisions(self, con, ts, n, overridden):
        for i in range(n):
            did = 1000 + i
            con.execute("INSERT INTO triage_decisions VALUES(?,?, 'dismiss', '')", (did, ts + 60))
            if i < overridden:
                fb(con, did, "restore", ts=ts + 3600)

    def test_rolls_back_when_overridden_more_than_before(self):
        con = mem()
        ts = self.history()
        self.decisions(con, ts, 12, 6)
        self.assertIn("Rolled back", triage.revert_if_worse(con))
        self.assertEqual(self.rules.read_text(), "- old\n")
        self.assertEqual(json.loads(self.hist.read_text().splitlines()[-1])["reverted"], ts)
        self.assertEqual(triage.revert_if_worse(con), "")                   # only once

    def test_leaves_good_or_young_rewrites_alone(self):
        con = mem()
        ts = self.history()
        self.decisions(con, ts, 12, 1)                                       # 8% overridden
        self.assertEqual(triage.revert_if_worse(con), "")
        con2 = mem()
        ts = self.history(age_days=1)                                        # too soon
        self.decisions(con2, ts, 12, 9)
        self.assertEqual(triage.revert_if_worse(con2), "")

    def test_respects_a_hand_edit_and_unapplied_proposals(self):
        con = mem()
        ts = self.history()
        self.decisions(con, ts, 12, 9)
        self.rules.write_text("- my own edit\n")
        self.assertEqual(triage.revert_if_worse(con), "")
        self.assertEqual(self.rules.read_text(), "- my own edit\n")
        self.history(applied=False)
        self.assertEqual(triage.revert_if_worse(con), "")

    def test_not_a_rollback_if_it_was_already_this_bad(self):
        con = mem()
        ts = self.history()
        for i in range(12):                                                  # before the rewrite: 50% overridden too
            con.execute("INSERT INTO triage_decisions VALUES(?,?, 'dismiss', '')", (2000 + i, ts - 86400))
            if i < 6:
                fb(con, 2000 + i, "restore", ts=ts - 80000)
        self.decisions(con, ts, 12, 6)
        self.assertEqual(triage.revert_if_worse(con), "")


class OverrideRate(unittest.TestCase):
    def test_counts_only_reversals_after_the_decision(self):
        con = mem()
        now = int(time.time())
        con.executemany("INSERT INTO triage_decisions VALUES(?,?,?,?)", [(1, now - 100, "dismiss", ""), (2, now - 100, "accept", ""), (3, now - 100, "dismiss", "")])
        fb(con, 1, "restore", ts=now - 50)    # override
        fb(con, 2, "dismiss", ts=now - 50)    # override
        fb(con, 3, "dismiss", ts=now - 50)    # agrees with triage: not an override
        fb(con, 1, "restore", ts=now - 500)   # before the decision: not an override
        self.assertEqual(triage.overrides_note(con), " Override rate: 2/3 (60 days).")

    def test_silent_before_any_decision(self):
        self.assertEqual(triage.overrides_note(mem()), "")


class Outcomes(unittest.TestCase):
    def test_verdict_thresholds(self):
        v = outcomes.verdict_source
        self.assertEqual(v(0, 0, 0, 0, 2, 2.8)[0], "early")
        self.assertEqual(v(0, 0, 0, 0, 30, 2.8)[0], "silent")
        self.assertEqual(v(20, 2.0, 0, 0, 3, 2.8)[0], "early")        # accepted days ago: too soon whatever the numbers
        self.assertEqual(v(5, 1.5, 0, 0, 30, 2.8)[0], "early")        # too few stories
        self.assertEqual(v(10, 2.0, 0, 0, 30, 2.8)[0], "poor")
        self.assertEqual(v(10, 2.0, 0, 1, 30, 2.8)[0], "good")        # you engaged with one: never poor
        self.assertEqual(v(10, 2.0, 3, 0, 30, 2.8)[0], "good")        # 30% rated 4-5
        self.assertEqual(v(10, 3.2, 0, 0, 30, 2.8)[0], "good")        # clearly above the hub average
        self.assertEqual(v(10, 2.7, 1, 0, 30, 2.8)[0], "ok")

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        p = mock.patch.object(db, "ROOT", self.dir)
        p.start()
        self.addCleanup(p.stop)

    def world(self, importances, engaged_ids=(), lock=0, protect=False, age_days=30):
        now = int(time.time())
        con = mem()
        con.executescript("""CREATE TABLE items (id INTEGER PRIMARY KEY, source TEXT, fetched INTEGER, enriched INTEGER, importance INTEGER, saved INTEGER DEFAULT 0, read INTEGER DEFAULT 0, title TEXT DEFAULT '', tags TEXT DEFAULT '');
            CREATE TABLE sources (name TEXT PRIMARY KEY, tune TEXT DEFAULT '', tune_lock INTEGER DEFAULT 0);
            CREATE TABLE follows (term TEXT PRIMARY KEY, added INTEGER);
            CREATE TABLE feedback (item_id INTEGER, vote INTEGER, ts INTEGER);
            CREATE TABLE clicks (item_id INTEGER, day TEXT, n INTEGER);""")
        feed = {"name": "Blog X", "url": "https://x.example/feed"}
        if protect:
            feed["protect"] = True
        (self.dir / "sources.json").write_text(json.dumps({"feeds": [feed]}))
        con.execute("INSERT INTO discoveries(id, kind, name, extra, status) VALUES(1,'source','Blog X','https://x.example/feed','accepted')")
        con.execute("INSERT INTO sources(name, tune_lock) VALUES('Blog X', ?)", (lock,))
        for i, imp in enumerate(importances):
            con.execute("INSERT INTO items(id, source, fetched, enriched, importance, saved) VALUES(?,?,?,2,?,?)",
                        (i + 1, "Blog X", now - age_days * 86400 + 60 + i, imp, 1 if (i + 1) in engaged_ids else 0))
        for j in range(60):   # the rest of the hub averages 3.0
            con.execute("INSERT INTO items(id, source, fetched, enriched, importance) VALUES(?,'Other',?,2,3)", (900 + j, now - 86400))
        con.execute("INSERT INTO meta VALUES('rubric_since', 0)")
        return con

    def test_poor_source_is_muted_only_with_apply(self):
        con = self.world([2] * 10)
        res = outcomes.run(con)
        self.assertEqual((res[0][2], con.execute("SELECT tune FROM sources").fetchone()[0]), ("poor", ""))
        outcomes.run(con, apply=True)
        self.assertEqual(con.execute("SELECT tune FROM sources").fetchone()[0], "muted")
        self.assertEqual(con.execute("SELECT verdict, acted FROM outcomes WHERE name='Blog X'").fetchone()[:], ("poor", 1))

    def test_locked_protected_and_engaged_sources_are_never_muted(self):
        for kw in ({"lock": 1}, {"protect": True}):
            con = self.world([2] * 10, **kw)
            outcomes.run(con, apply=True)
            self.assertEqual(con.execute("SELECT tune FROM sources").fetchone()[0], "", kw)
        con = self.world([2] * 10, engaged_ids=(3,))
        res = outcomes.run(con, apply=True)
        self.assertEqual(res[0][2], "good")
        self.assertEqual(con.execute("SELECT tune FROM sources").fetchone()[0], "")

    def test_labels_turn_clear_verdicts_into_keep_and_drop(self):
        con = self.world([2] * 10)
        outcomes.run(con)
        self.assertEqual(outcomes.labels(con), {1: "drop"})
        con = self.world([5] * 10)
        outcomes.run(con)
        self.assertEqual(outcomes.labels(con), {1: "keep"})
        con = self.world([3] * 10, age_days=2)
        outcomes.run(con)
        self.assertEqual(outcomes.labels(con), {})                         # early = no label

    def test_follow_with_no_mentions_is_unused(self):
        con = self.world([3])
        con.execute("INSERT INTO discoveries(id, kind, name, status) VALUES(2,'agent','someone/cool-tool','accepted')")
        con.execute("INSERT INTO follows VALUES('cool-tool', ?)", (int(time.time()) - 30 * 86400,))
        res = {n: v for k, n, v, d, a in outcomes.run(con) if k == "follow"}
        self.assertEqual(res, {"cool-tool": "unused"})
        con.execute("INSERT INTO items(id, source, fetched, enriched, importance, title) VALUES(500,'Z',?,2,3,'Cool-Tool v2 released')", (int(time.time()),))
        res = {n: v for k, n, v, d, a in outcomes.run(con) if k == "follow"}
        self.assertEqual(res, {"cool-tool": "active"})


if __name__ == "__main__":
    unittest.main()


class Explore(unittest.TestCase):
    def rows(self):
        return [{"id": 1, "name": "Another npm agent skills pack", "blurb": "agent skills for claude code", "score": 8},
                {"id": 2, "name": "Whale song decoder", "blurb": "unusual bioacoustics model from a small lab", "score": 7},
                {"id": 3, "name": "Low scorer", "blurb": "something new entirely different", "score": 5}]

    def test_picks_the_unfamiliar_high_scorer_not_the_familiar_one(self):
        known = ["claude code skills for agents", "agent skills collection for claude code"]
        self.assertEqual(triage.pick_explore(self.rows(), known, n=1), [2])        # id 1 scores higher but looks like what was accepted

    def test_low_scorers_are_never_rescued_and_nothing_known_means_score_decides(self):
        self.assertEqual(triage.pick_explore(self.rows(), [], n=5), [1, 2])
        self.assertEqual(triage.pick_explore([], ["x"]), [])

    def test_exploration_is_not_counted_as_a_decision_to_override(self):
        con = mem()
        now = int(time.time())
        con.executemany("INSERT INTO triage_decisions VALUES(?,?,?,?)", [(1, now - 100, "dismiss", ""), (2, now - 100, "explore", "")])
        fb(con, 2, "dismiss", ts=now - 50)
        self.assertEqual(triage.override_stats(con, now - 1000), (1, 0))
