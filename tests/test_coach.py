import json
import sqlite3
import time
import unittest

import coach

NOW = int(time.time())
DAY = 86400


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE items (id INTEGER PRIMARY KEY, url TEXT, title TEXT, source TEXT DEFAULT 'S', published INTEGER, summary TEXT DEFAULT '', snippet TEXT DEFAULT '',
        importance INTEGER DEFAULT 3, level INTEGER DEFAULT 2, tags TEXT DEFAULT '[]', category TEXT DEFAULT '', enriched INTEGER DEFAULT 2, group_id INTEGER,
        saved INTEGER DEFAULT 0, read INTEGER DEFAULT 0, kind TEXT DEFAULT 'news');
    CREATE TABLE feedback (item_id INTEGER PRIMARY KEY, vote INTEGER NOT NULL, ts INTEGER NOT NULL);
    CREATE TABLE notes (id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL, block INTEGER DEFAULT -1, start INTEGER DEFAULT 0, end INTEGER DEFAULT 0,
        quote TEXT DEFAULT '', color TEXT DEFAULT 'yellow', note TEXT DEFAULT '', ts INTEGER NOT NULL, upd INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE glossary (term TEXT PRIMARY KEY, definition TEXT NOT NULL, added INTEGER DEFAULT 0, category TEXT DEFAULT '');
    CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE lessons (day TEXT PRIMARY KEY, term TEXT NOT NULL, text TEXT NOT NULL);
    """)
    return con


def add(con, i, tags, level=2, imp=3, age=2, **kw):
    con.execute("INSERT INTO items(id,url,title,published,tags,level,importance,saved,read) VALUES(?,?,?,?,?,?,?,?,?)",
                (i, f"https://x/{i}", f"Story {i}", NOW - int(age * DAY), json.dumps(tags), level, imp, kw.get("saved", 0), kw.get("read", 0)))


class Gaps(unittest.TestCase):
    def setUp(self):
        self.con = mem()
        coach.ensure(self.con)

    def test_waits_for_enough_of_your_own_reading(self):
        for i in range(1, 12):
            add(self.con, i, ["rag"])
        g = coach.gaps(self.con)
        self.assertFalse(g["ready"])
        self.assertEqual((g["have"], g["need"]), (0, coach.GAP_MIN_ENGAGED_TOTAL))

    def test_untouched_topic_is_a_gap_and_a_read_one_is_not(self):
        for i in range(1, 13):                       # 12 agent stories you read
            add(self.con, i, ["agents"], read=1)
        for i in range(20, 30):                      # 10 security stories you never touched
            add(self.con, i, ["security"], level=1, imp=4)
        g = coach.gaps(self.con)
        self.assertTrue(g["ready"])
        tags = [x["tag"] for x in g["items"]]
        self.assertIn("security", tags)
        self.assertNotIn("agents", tags)
        self.assertEqual(g["items"][0]["start"]["level"], 1)       # starts you on the easiest important one

    def test_small_topics_are_not_gaps(self):
        for i in range(1, 13):
            add(self.con, i, ["agents"], read=1)
        for i in range(20, 24):
            add(self.con, i, ["tiny"])
        self.assertEqual([x["tag"] for x in coach.gaps(self.con)["items"]], [])

    def test_opens_count_as_engagement(self):
        for i in range(1, 13):
            add(self.con, i, ["evals"])
        self.con.executemany("INSERT INTO signals(item_id,ts,kind) VALUES(?,?,'open')", [(i, NOW) for i in range(1, 13)])
        self.assertEqual([x["tag"] for x in coach.gaps(self.con)["items"]], [])


class Ladder(unittest.TestCase):
    def test_level_and_next_level_shelf(self):
        con = mem()
        coach.ensure(con)
        for i in range(1, 5):
            add(con, i, ["rag"], level=1, read=1)     # four newcomer reads: ready for level 2
        add(con, 10, ["rag"], level=2, imp=4)         # the stretch story
        add(con, 11, ["rag"], level=1, imp=4)         # too easy for the shelf
        add(con, 12, ["rag"], level=3, imp=4)         # too hard
        lad = coach.ladder(con)
        t = lad["topics"][0]
        self.assertEqual((t["tag"], t["level"], t["ready"], t["next"]), ("rag", 1, True, 2))
        self.assertEqual([s["id"] for s in lad["shelf"]], [10])

    def test_not_ready_stays_at_level(self):
        con = mem()
        coach.ensure(con)
        add(con, 1, ["mcp"], level=2, read=1)
        add(con, 2, ["mcp"], level=2, read=1)
        add(con, 3, ["mcp"], level=1, read=1)
        add(con, 4, ["mcp"], level=2, imp=4)
        t = coach.ladder(con)["topics"][0]
        self.assertEqual((t["level"], t["ready"], t["next"]), (2, False, 2))   # only 2 at level 2: not yet 3
        self.assertEqual([s["id"] for s in coach.ladder(con)["shelf"]], [4])

    def test_too_few_reads_gives_no_level(self):
        con = mem()
        coach.ensure(con)
        add(con, 1, ["x"], read=1)
        self.assertEqual(coach.ladder(con)["topics"], [])


class Resurface(unittest.TestCase):
    def test_old_note_meets_newer_story_on_same_topic(self):
        con = mem()
        coach.ensure(con)
        add(con, 1, ["rag", "embeddings"], age=40)
        add(con, 2, ["rag"], age=3, imp=4)             # newer, shares a tag
        add(con, 3, ["robots"], age=3, imp=4)          # unrelated
        add(con, 4, ["rag"], age=60, imp=4)            # older than the note
        con.execute("INSERT INTO notes(item_id,quote,note,ts) VALUES(1,'chunk size matters','try 512',?)", (NOW - 30 * DAY,))
        out = coach.resurface(con)
        self.assertEqual(len(out), 1)
        self.assertEqual([s["id"] for s in out[0]["since"]], [2])

    def test_recent_notes_and_empty_notes_are_left_alone(self):
        con = mem()
        coach.ensure(con)
        add(con, 1, ["rag"], age=5)
        add(con, 2, ["rag"], age=1, imp=4)
        con.execute("INSERT INTO notes(item_id,quote,note,ts) VALUES(1,'q','',?)", (NOW - 2 * DAY,))
        con.execute("INSERT INTO notes(item_id,quote,note,ts) VALUES(1,'','',?)", (NOW - 30 * DAY,))
        self.assertEqual(coach.resurface(con), [])


class Course(unittest.TestCase):
    def setUp(self):
        self.con = mem()
        coach.ensure(self.con)
        for i in range(1, 9):
            add(self.con, i, ["agent-evals"], level=1 + i % 3)
        self.con.execute("INSERT INTO glossary(term,definition) VALUES('Eval','A test for a model.')")
        self.con.execute("INSERT INTO glossary(term,definition) VALUES('Rubric','Scoring guide.')")

    def test_plan_keeps_only_real_ids_and_terms(self):
        fake = lambda s, u: {"intro": "Intro.", "terms": ["Eval", "Made up"], "stories": [{"id": 3, "why": "start"}, {"id": 999, "why": "ghost"},
                                                                                        {"id": 5, "why": "next"}, {"id": 3, "why": "dup"}, {"id": 7, "why": "end"}]}
        c = coach.make_course(self.con, "agent evals", ask_json=fake)
        kinds = [(s["kind"], s.get("id") or s.get("term")) for s in c["steps"]]
        self.assertEqual(kinds, [("term", "Eval"), ("story", 3), ("story", 5), ("story", 7)])
        self.assertEqual((c["done"], c["total"]), (0, 4))
        self.assertEqual(c["steps"][1]["story"]["id"], 3)

    def test_progress_is_saved(self):
        fake = lambda s, u: {"intro": "i", "terms": [], "stories": [{"id": i, "why": "w"} for i in (1, 2, 3)]}
        c = coach.make_course(self.con, "agent evals", ask_json=fake)
        c = coach.mark_step(self.con, c["id"], 1, True)
        self.assertEqual(c["done"], 1)
        self.assertEqual(coach.list_courses(self.con)[0]["done"], 1)
        with self.assertRaises(ValueError):
            coach.mark_step(self.con, c["id"], 9, True)
        coach.delete_course(self.con, c["id"])
        self.assertEqual(coach.list_courses(self.con), [])

    def test_thin_plan_or_thin_topic_is_refused(self):
        with self.assertRaises(ValueError):
            coach.make_course(self.con, "agent evals", ask_json=lambda s, u: {"stories": [{"id": 1, "why": "x"}]})
        with self.assertRaises(ValueError):
            coach.make_course(self.con, "quantum knitting", ask_json=lambda s, u: {})
        with self.assertRaises(ValueError):
            coach.make_course(self.con, " ", ask_json=lambda s, u: {})


class Prereqs(unittest.TestCase):
    def test_links_land_on_real_terms_and_never_on_themselves(self):
        con = mem()
        coach.ensure(con)
        con.executemany("INSERT INTO glossary(term,definition) VALUES(?,'d')", [("Token",), ("Embedding",), ("RAG (retrieval-augmented generation)",), ("Transformer",)])
        fake = lambda s, u: {"links": {"RAG (retrieval-augmented generation)": ["embedding", "Vector soup", "RAG (retrieval-augmented generation)", "Token", "Token"],
                                       "Token": [], "Embedding": ["Token"]}}
        n = coach.build_prereqs(con, ask_json=fake)
        self.assertEqual(n, 3)                         # Transformer was skipped by the model: left for the next run
        m = coach.prereq_map(con)
        self.assertEqual(m["RAG (retrieval-augmented generation)"], ["Embedding", "Token"])
        self.assertEqual(m["Embedding"], ["Token"])
        self.assertNotIn("Token", m)                   # no prereqs: not in the map
        self.assertEqual(coach.build_prereqs(con, ask_json=lambda s, u: {"links": {"Transformer": ["Token"]}}), 1)
        self.assertEqual(coach.build_prereqs(con, ask_json=fake), 0)   # everything linked: no call needed


class LevelFeedback(unittest.TestCase):
    def test_hard_and_easy_bend_the_level_and_count_as_engagement(self):
        con = mem()
        coach.ensure(con)
        for i in range(1, 5):
            add(con, i, ["rag"], level=2)              # four level-2 stories, none opened
        for i in range(1, 5):
            coach.set_level_fb(con, i, "hard")         # all too hard: you are below level 2
        t = coach.ladder(con)["topics"][0]
        self.assertEqual((t["tag"], t["level"], t["engaged"]), ("rag", 1, 4))
        for i in range(1, 5):
            coach.set_level_fb(con, i, "easy")         # all too easy: you are above level 2
        self.assertEqual(coach.ladder(con)["topics"][0]["level"], 3)

    def test_toggle_off_validation_and_clamping(self):
        con = mem()
        coach.ensure(con)
        add(con, 1, ["x"], level=1)
        self.assertEqual(coach.set_level_fb(con, 1, "hard"), "hard")
        self.assertEqual(coach.shown_level(1, "hard"), 1)      # never below 1
        self.assertEqual(coach.shown_level(3, "easy"), 3)      # never above 3
        self.assertEqual(coach.set_level_fb(con, 1, ""), "")
        self.assertEqual(coach.level_fbs(con), {})
        with self.assertRaises(ValueError):
            coach.set_level_fb(con, 1, "meh")
        with self.assertRaises(ValueError):
            coach.set_level_fb(con, 99, "hard")


class Session(unittest.TestCase):
    def setUp(self):
        self.con = mem()
        self.con.execute("INSERT INTO meta VALUES('experiments_off','1')")      # the session-size experiment would randomly trim the plan to 3
        coach.ensure(self.con)
        for i in range(1, 11):
            add(self.con, i, ["rag"], level=1, read=1)       # you read newcomer RAG: ready for level 2
        add(self.con, 20, ["rag"], level=2, imp=4)            # the level-up story
        for i in range(30, 42):
            add(self.con, i, ["security"], level=1, imp=4)    # a blind spot
        self.con.execute("INSERT INTO glossary(term,definition) VALUES('Security basics','Keeping systems safe.')")
        fake = lambda s, u: {"intro": "i", "terms": ["Security basics"], "stories": [{"id": i, "why": "w"} for i in (30, 31, 32)]}
        self.course = coach.make_course(self.con, "security", ask_json=fake)

    def test_plan_has_course_step_level_up_and_new_topic(self):
        d = coach.session(self.con)
        kinds = [i["kind"] for i in d["items"]]
        self.assertEqual(kinds[0], "step")
        self.assertIn("story", kinds)
        self.assertIn("gap", kinds)
        self.assertLessEqual(d["total"], coach.SESSION_MAX)
        self.assertEqual((d["done"], d["streak"]), (0, 0))

    def test_new_topic_differs_from_the_step_up_topic(self):
        for i in range(50, 62):
            add(self.con, i, ["rag"], level=2, imp=4)         # rag is both a level-up topic and (untouched level-2 stories) not a gap: no clash allowed
        d = coach.session(self.con)
        tags = [i.get("tag") for i in d["items"] if i["kind"] == "gap"]
        self.assertNotIn("rag", tags)

    def test_ticking_an_item_keeps_the_list_stable_and_updates_the_course_and_streak(self):
        d = coach.session(self.con)
        keys = [i["key"] for i in d["items"]]
        step_key = d["items"][0]["key"]
        d2 = coach.mark_done(self.con, step_key)
        self.assertEqual([i["key"] for i in d2["items"]], keys)           # no reshuffle
        self.assertEqual((d2["done"], d2["streak"]), (1, 1))
        _, cid, idx = step_key.split(":")
        self.assertEqual(coach.get_course(self.con, int(cid))["steps"][int(idx)]["done"], True)
        d3 = coach.mark_done(self.con, step_key, False)
        self.assertEqual((d3["done"], d3["streak"]), (0, 0))
        with self.assertRaises(ValueError):
            coach.mark_done(self.con, "story:12345")

    def test_streak_counts_consecutive_days(self):
        now = int(time.time())
        for back in (0, 1, 2, 4):
            self.con.execute("INSERT INTO coach_session(day,key,ts) VALUES(?,?,?)", (coach._day(now - back * DAY), f"k{back}", now))
        self.assertEqual(coach.streak(self.con, now), 3)                  # 4 days ago does not connect
        self.assertEqual(coach.streak(self.con, now + 2 * DAY), 0)        # two idle days: broken

    def test_empty_hub_gives_an_empty_session(self):
        con = mem()
        coach.ensure(con)
        d = coach.session(con)
        self.assertEqual((d["total"], d["done"]), (0, 0))


class RateItem(unittest.TestCase):
    def setUp(self):
        self.con = mem()
        self.con.execute("INSERT INTO meta VALUES('experiments_off','1')")
        coach.ensure(self.con)
        import gold
        gold.ensure(self.con)
        for i in range(1, 7):
            add(self.con, i, ["x"])
            self.con.execute("INSERT INTO gold(item_id,score,ts,haiku) VALUES(?,NULL,?,3)", (i, NOW))

    def test_session_offers_three_unrated_stories_without_the_scorers_score(self):
        d = coach.session(self.con)
        it = next(i for i in d["items"] if i["kind"] == "rate")
        self.assertEqual(len(it["stories"]), 3)
        self.assertEqual((it["answered"], it["done"]), (0, False))
        self.assertTrue(all("importance" not in s and "haiku" not in s for s in it["stories"]))

    def test_rating_saves_to_the_answer_key_and_completes_the_item_and_the_streak(self):
        d = coach.session(self.con)
        it = next(i for i in d["items"] if i["kind"] == "rate")
        ids = [s["id"] for s in it["stories"]]
        d = coach.rate(self.con, ids[0], score=4, level=1)
        self.assertEqual(next(i for i in d["items"] if i["kind"] == "rate")["answered"], 1)
        self.assertEqual(self.con.execute("SELECT score FROM gold WHERE item_id=?", (ids[0],)).fetchone()[0], 4)
        self.assertEqual(self.con.execute("SELECT level FROM level_gold WHERE item_id=?", (ids[0],)).fetchone()[0], 1)
        self.assertEqual(d["streak"], 0)                                   # not complete yet
        coach.rate(self.con, ids[1], score=-1)                             # not about AI counts as answered
        d = coach.rate(self.con, ids[2], score=0, level=3)                 # so does skip
        r = next(i for i in d["items"] if i["kind"] == "rate")
        self.assertEqual((r["answered"], r["done"], d["streak"]), (3, True, 1))

    def test_refuses_stories_that_are_not_todays_and_bad_values(self):
        d = coach.session(self.con)
        ids = [s["id"] for s in next(i for i in d["items"] if i["kind"] == "rate")["stories"]]
        other = next(i for i in range(1, 7) if i not in ids)
        with self.assertRaises(ValueError):
            coach.rate(self.con, other, score=3)
        with self.assertRaises(ValueError):
            coach.rate(self.con, ids[0], level=9)
        with self.assertRaises(ValueError):
            coach.rate(self.con, ids[0], score=9)

    def test_stops_offering_once_the_key_is_big_enough(self):
        for i in range(100, 100 + coach.RATE_ENOUGH):
            self.con.execute("INSERT INTO gold(item_id,score,ts,haiku) VALUES(?,3,?,3)", (i, NOW))
        for i in range(100, 100 + coach.RATE_ENOUGH // 4):
            self.con.execute("INSERT INTO level_gold(item_id,level,ts) VALUES(?,2,?)", (i, NOW))
        self.assertEqual(coach.rate_stories(self.con), [])


class Recap(unittest.TestCase):
    def test_counts_week_and_flags_stalled_course_and_level_ups(self):
        con = mem()
        coach.ensure(con)
        now = int(time.time())
        for i in range(1, 6):
            add(con, i, ["rag"], level=1, read=1)
        steps = [{"kind": "story", "id": 1, "why": "", "done": True, "ts": now - DAY}, {"kind": "term", "term": "A", "why": "", "done": True, "ts": now - DAY},
                 {"kind": "story", "id": 2, "why": "", "done": False}]
        stale = [{"kind": "story", "id": 3, "why": "", "done": True, "ts": now - 20 * DAY}, {"kind": "story", "id": 4, "why": "", "done": False}]
        con.execute("INSERT INTO courses(topic,ts,intro,steps) VALUES('Active',?,'',?)", (now - 3 * DAY, json.dumps(steps)))
        con.execute("INSERT INTO courses(topic,ts,intro,steps) VALUES('Old',?,'',?)", (now - 30 * DAY, json.dumps(stale)))
        con.execute("INSERT INTO coach_session(day,key,ts) VALUES(?,?,?)", (coach._day(now), "k", now))
        con.execute("INSERT INTO meta VALUES('coach_levels', ?)", (json.dumps({"rag": 1}),))
        add(con, 6, ["rag"], level=2, read=1)
        add(con, 7, ["rag"], level=2, read=1)
        r = coach.recap(con, now)
        self.assertEqual((r["days"], r["items"], r["steps"], r["terms"], r["finished"]), (1, 1, 2, 1, 0))
        self.assertEqual([s["topic"] for s in r["stalled"]], ["Old"])
        self.assertEqual(r["moved"], [{"tag": "rag", "from": 1, "to": 2}])
        self.assertTrue(any("Stalled" in l for l in r["lines"]) and any("Level up" in l for l in r["lines"]))

    def test_quiet_week_still_says_so(self):
        con = mem()
        coach.ensure(con)
        self.assertEqual(coach.recap(con)["lines"], ["No session items ticked off this week."])

    def test_weekly_push_once_per_iso_week_on_sunday_evening(self):
        import notifier
        con = mem()
        coach.ensure(con)
        sent = []
        real = notifier.send
        notifier.send = lambda cfg, kind, title, msg, con=None, **kw: sent.append((kind, title)) or "sent"
        try:
            sun = time.mktime((2026, 11, 8, 18, 0, 0, 0, 0, -1))
            self.assertEqual(coach.ensure_weekly(con, {}, sun - 2 * DAY), 0)       # Friday
            self.assertEqual(coach.ensure_weekly(con, {}, sun - 3 * 3600), 0)       # Sunday 15:00
            self.assertEqual(coach.ensure_weekly(con, {}, sun), 1)
            self.assertEqual(coach.ensure_weekly(con, {}, sun + 600), 0)            # already sent this week
            self.assertEqual(sent, [("report", "Your week of learning")])
            self.assertEqual(coach.ensure_weekly(con, {}, sun + 7 * DAY), 1)        # next Sunday
        finally:
            notifier.send = real


class Loops(unittest.TestCase):
    def test_peers_and_loops_are_removed(self):
        out = coach.acyclic({"A": ["B"], "B": ["A"], "C": ["D"], "D": ["E"], "E": ["C"], "F": ["A"]})
        self.assertNotIn("A", out)                      # A and B list each other: peers, no link either way
        self.assertEqual(out["F"], ["A"])               # untouched
        links = [(t, p) for t, ps in out.items() for p in ps]
        self.assertEqual(len([l for l in links if l[0] in "CDE"]), 2)   # the three-term loop loses exactly one link
        for t in "CDE":                                 # and nothing loops any more
            seen, todo = set(), [t]
            while todo:
                x = todo.pop()
                for p in out.get(x, []):
                    self.assertNotEqual(p, t)
                    if p not in seen:
                        seen.add(p)
                        todo.append(p)


if __name__ == "__main__":
    unittest.main()
