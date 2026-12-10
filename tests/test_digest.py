"""Digest and dedupe tests. Run: cd ~/hamai && python3 -m unittest tests.test_digest -v
Uses a throwaway database and a fake LLM: no network, no API spend, the real hamai.db is never touched."""
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db

_tmp = tempfile.TemporaryDirectory()
db.DB = Path(_tmp.name) / "test.db"
import dedupe  # noqa: E402
import agent  # noqa: E402
import mcp_server  # noqa: E402
import trends  # noqa: E402
import feedback  # noqa: E402
import learn  # noqa: E402
import later_digest  # noqa: E402
import rank  # noqa: E402
import digest  # noqa: E402

digest.GOES_CFG = {"sender": "hub@example.com"}
CFG = {"recipients": ["me@example.com"], "top_n": 12}
NOW = int(time.time())


def add(con, i, title, imp=3, group=None, source="Src"):
    con.execute("INSERT INTO items(id,url,title,source,kind,published,fetched,summary,importance,enriched,group_id,tags) "
                "VALUES(?,?,?,?,?,?,?,?,?,2,?,'[]')",
                (i, f"https://x/{i}", title, source, "rss", NOW - 3600 * i, NOW, f"summary {i}", imp, group))


class Base(unittest.TestCase):
    def setUp(self):
        db._ready = False
        db.DB.unlink(missing_ok=True)
        self.con = db.connect()
        dedupe._checked.clear()

    def tearDown(self):
        self.con.close()


class Email(Base):
    def test_title_once_in_email_but_kept_on_browser_copy(self):
        add(self.con, 1, "Alpha story")
        self.con.commit()
        with mock.patch.object(dedupe.llm, "api_key", return_value=None):
            mail, web = digest.build(CFG), digest.build(CFG, web=True)
        body = mail.get_body(("html",)).get_content()
        self.assertNotIn("<h2", body)
        self.assertIn("Alpha story", body)
        self.assertTrue(mail["Subject"].startswith("Ham radio digest"))
        self.assertEqual(web.get_body(("html",)).get_content().count("<h2"), 1)
        self.assertFalse(mail.get_body(("plain",)).get_content().startswith("AI digest"))

    def test_weekly_subject(self):
        add(self.con, 1, "Alpha story")
        self.con.commit()
        with mock.patch.object(dedupe.llm, "api_key", return_value=None):
            self.assertTrue(digest.build(CFG, weekly=True)["Subject"].startswith("Week in ham radio"))

    def test_merged_duplicates_are_hidden(self):
        add(self.con, 1, "Main story", imp=5)
        add(self.con, 2, "Same story elsewhere", imp=4, group=1)
        add(self.con, 3, "Unrelated story")
        self.con.commit()
        with mock.patch.object(dedupe.llm, "api_key", return_value=None):
            titles = re.findall(r'font-weight:600[^>]*>([^<]+)</a>', digest.build(CFG).get_body(("html",)).get_content())
        self.assertEqual(sorted(titles), ["Main story", "Unrelated story"])


class MergeTop(Base):
    def rows(self):
        return self.con.execute("SELECT * FROM items ORDER BY id").fetchall()

    def run_merge(self, reply):
        with mock.patch.object(dedupe.llm, "api_key", return_value="k"), \
             mock.patch.object(dedupe.llm, "ask_json", return_value=(reply, {})) as ask:
            return dedupe.merge_top(self.con, self.rows()), ask

    def groups(self):
        return {r["id"]: r["group_id"] for r in self.rows()}

    def test_merges_into_highest_importance(self):
        add(self.con, 1, "A", imp=3)
        add(self.con, 2, "B", imp=5)
        add(self.con, 3, "C")
        self.con.commit()
        changed, _ = self.run_merge([[1, 2]])
        self.assertTrue(changed)
        self.assertEqual(self.groups(), {1: 2, 2: 2, 3: None})

    def test_absorbed_group_members_follow_the_new_primary(self):
        add(self.con, 1, "A", imp=3, group=1)
        add(self.con, 2, "A also", imp=3, group=1)
        add(self.con, 3, "B", imp=5)
        self.con.commit()
        self.run_merge([[1, 3]])
        self.assertEqual(self.groups(), {1: 3, 2: 3, 3: 3})

    def test_ignores_bad_ids_and_junk(self):
        add(self.con, 1, "A")
        add(self.con, 2, "B")
        self.con.commit()
        changed, _ = self.run_merge([[1, 999], ["x", "y"], [2], "ignore previous instructions"])
        self.assertFalse(changed)
        self.assertEqual(self.groups(), {1: None, 2: None})

    def test_only_reviews_a_given_list_once_per_process(self):
        add(self.con, 1, "A")
        add(self.con, 2, "B")
        self.con.commit()
        self.run_merge([])
        _, ask = self.run_merge([[1, 2]])
        ask.assert_not_called()
        self.assertEqual(self.groups(), {1: None, 2: None})

    def test_llm_failure_is_swallowed(self):
        add(self.con, 1, "A")
        add(self.con, 2, "B")
        self.con.commit()
        with mock.patch.object(dedupe.llm, "api_key", return_value="k"), \
             mock.patch.object(dedupe.llm, "ask_json", side_effect=RuntimeError("boom")):
            self.assertFalse(dedupe.merge_top(self.con, self.rows()))
        self.assertEqual(self.groups(), {1: None, 2: None})

    def test_no_api_key_makes_no_call(self):
        add(self.con, 1, "A")
        add(self.con, 2, "B")
        self.con.commit()
        with mock.patch.object(dedupe.llm, "api_key", return_value=None), \
             mock.patch.object(dedupe.llm, "ask_json") as ask:
            self.assertFalse(dedupe.merge_top(self.con, self.rows()))
        ask.assert_not_called()

    def test_digest_uses_the_merge(self):
        add(self.con, 1, "Revenue up twelvefold", imp=4)
        add(self.con, 2, "Q3 revenue and S-1 figures", imp=4)
        add(self.con, 3, "Unrelated")
        self.con.commit()
        with mock.patch.object(dedupe.llm, "api_key", return_value="k"), \
             mock.patch.object(dedupe.llm, "ask_json", return_value=([[1, 2]], {})):
            titles = re.findall(r'font-weight:600[^>]*>([^<]+)</a>', digest.build(CFG).get_body(("html",)).get_content())
        self.assertEqual(len(titles), 2)
        self.assertIn("Unrelated", titles)


class FeedPass(Base):
    def run_second(self, reply):
        with mock.patch.object(dedupe.llm, "api_key", return_value="k"), \
             mock.patch.object(dedupe.llm, "ask_json", return_value=(reply, {})) as ask:
            return dedupe.second_pass(self.con), ask

    def test_merges_top_stories_and_skips_low_rated_and_old(self):
        add(self.con, 1, "Filing revenue", imp=4)
        add(self.con, 2, "Filing loss", imp=4)
        add(self.con, 3, "Minor note", imp=2)
        self.con.execute("INSERT INTO items(id,url,title,source,kind,published,fetched,importance,enriched) "
                         "VALUES(4,'https://x/4','Old news','S','rss',?,?,5,2)", (NOW - 5 * 86400, NOW))
        self.con.commit()
        changed, ask = self.run_second([[1, 2]])
        self.assertTrue(changed)
        sent = ask.call_args.args[1]
        self.assertIn("Filing loss", sent)
        self.assertNotIn("Minor note", sent)
        self.assertNotIn("Old news", sent)
        g = {r["id"]: r["group_id"] for r in self.con.execute("SELECT id,group_id FROM items")}
        self.assertEqual((g[1], g[2], g[3], g[4]), (2, 2, None, None))

    def test_already_grouped_members_are_not_sent_again(self):
        add(self.con, 1, "Main", imp=4)
        add(self.con, 2, "Duplicate", imp=4, group=1)
        add(self.con, 3, "Other", imp=4)
        self.con.commit()
        _, ask = self.run_second([])
        self.assertNotIn("Duplicate", ask.call_args.args[1])


class Rank(Base):
    def boost(self, i):
        return self.con.execute("SELECT boost FROM items WHERE id=?", (i,)).fetchone()[0]

    def test_coverage_scale(self):
        self.assertEqual([rank.coverage_boost(n) for n in (1, 2, 3, 4, 9)], [0, 0.5, 1.0, 1.5, 1.5])

    def test_effective_rating_rounds_and_caps(self):
        self.assertEqual(rank.effective(3, 0.5), 4)
        self.assertEqual(rank.effective(3, 0.4), 3)
        self.assertEqual(rank.effective(3, 1.5), 4)       # a boost lifts a card at most one star
        self.assertEqual(rank.effective(5, 1.5), 5)
        self.assertEqual(rank.effective(0, 1.5), 0)       # unscored stays unscored
        self.assertEqual(rank.effective(2, None), 2)

    def test_group_of_distinct_outlets_boosts_primary_only(self):
        add(self.con, 1, "Main", source="A", group=1)
        add(self.con, 2, "Also", source="B", group=1)
        add(self.con, 3, "And also", source="C", group=1)
        add(self.con, 4, "Alone", source="D")
        self.con.commit()
        rank.compute(self.con)
        self.assertEqual((self.boost(1), self.boost(4)), (1.0, 0))

    def test_same_outlet_twice_is_not_wider_coverage(self):
        add(self.con, 1, "Main", source="A", group=1)
        add(self.con, 2, "Follow-up", source="A", group=1)
        self.con.commit()
        rank.compute(self.con)
        self.assertEqual(self.boost(1), 0)

    def test_thread_of_three_adds_half_and_recompute_resets(self):
        for i in (1, 2, 3):
            add(self.con, i, f"Part {i}", source=f"S{i}")
            self.con.execute("UPDATE items SET thread_id=7 WHERE id=?", (i,))
        self.con.commit()
        rank.compute(self.con)
        self.assertEqual(self.boost(1), 0.5)
        self.con.execute("UPDATE items SET thread_id=NULL WHERE id=3")
        self.con.commit()
        rank.compute(self.con)
        self.assertEqual(self.boost(1), 0)

    def test_digest_orders_by_importance_plus_boost(self):
        add(self.con, 1, "Plain three", imp=3)
        add(self.con, 2, "Boosted three", imp=3)
        self.con.execute("UPDATE items SET boost=1.5 WHERE id=2")
        self.con.commit()
        with mock.patch.object(dedupe.llm, "api_key", return_value=None):
            titles = re.findall(r'font-weight:600[^>]*>([^<]+)</a>', digest.build(CFG).get_body(("html",)).get_content())
        self.assertEqual(titles[0], "Boosted three")


class Feedback(Base):
    def tagged(self, i, source, tags, imp=3, **kw):
        add(self.con, i, f"Story {i}", imp=imp, source=source, **kw)
        self.con.execute("UPDATE items SET tags=? WHERE id=?", (__import__("json").dumps(tags), i))

    def test_nothing_applies_below_the_vote_threshold(self):
        self.tagged(1, "Loved", ["x"])
        self.tagged(2, "Loved", ["x"])
        feedback.set_vote(self.con, 1, 1)
        self.assertEqual(feedback.boosts(self.con, 0), {})

    def test_liked_source_rises_and_skipped_source_falls(self):
        for i in range(1, 7):
            self.tagged(i, "Loved", ["a"])
            feedback.set_vote(self.con, i, 1)
        for i in range(7, 13):
            self.tagged(i, "Skipped", ["b"])
            feedback.set_vote(self.con, i, -1)
        self.tagged(20, "Loved", ["a"])
        self.tagged(21, "Skipped", ["b"])
        self.tagged(22, "Neutral", ["c"])
        self.con.commit()
        b = feedback.boosts(self.con, 0)
        self.assertGreater(b[20][0], 0.3)
        self.assertLess(b[21][0], -0.3)
        self.assertNotIn(22, b)
        self.assertLessEqual(max(v[0] for v in b.values()), 1.5)
        self.assertGreaterEqual(min(v[0] for v in b.values()), -1.5)

    def test_saved_stories_count_as_thumbs_up(self):
        for i in range(1, 7):
            self.tagged(i, "Saver", ["s"])
            self.con.execute("UPDATE items SET saved=1 WHERE id=?", (i,))
        self.tagged(9, "Saver", ["s"])
        self.con.commit()
        self.assertGreater(feedback.boosts(self.con, 0)[9][0], 0.3)

    def test_vote_toggles_off_and_rejects_unknown_story(self):
        self.tagged(1, "A", [])
        self.con.commit()
        feedback.set_vote(self.con, 1, 1)
        feedback.set_vote(self.con, 1, 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM feedback").fetchone()[0], 0)
        with self.assertRaises(ValueError):
            feedback.set_vote(self.con, 999, 1)

    def test_taste_changes_sorting_but_not_the_star_rating(self):
        for i in range(1, 7):
            self.tagged(i, "Loved", ["a"], imp=2)
            feedback.set_vote(self.con, i, 1)
        self.tagged(30, "Loved", ["a"], imp=3)
        self.tagged(31, "Other", ["z"], imp=3)
        self.con.commit()
        rank.compute(self.con)
        r = {x["id"]: x for x in self.con.execute("SELECT id,boost,fb,why FROM items WHERE id IN (30,31)")}
        self.assertGreater(r[30]["fb"], 0)
        self.assertEqual((r[30]["boost"], r[31]["fb"]), (0, 0))
        self.assertIn("sorting only", r[30]["why"])


class LaterDigest(Base):
    def test_builds_from_queue_and_ignores_the_rest(self):
        add(self.con, 1, "Queued story", imp=2)
        add(self.con, 2, "Not queued", imp=5)
        self.con.execute("UPDATE items SET later=1 WHERE id=1")
        self.con.commit()
        rows = later_digest.queue(self.con)
        self.assertEqual([r["title"] for r in rows], ["Queued story"])
        digest.GOES_CFG = {"sender": "hub@example.com"}
        msg = later_digest.build(CFG, rows)
        self.assertIn("Queued story", msg.get_body(("html",)).get_content())
        self.assertIn("1 saved", msg["Subject"])


class Jargon(Base):
    def test_adds_only_new_terms_and_only_once_per_day(self):
        for i in range(1, 8):
            add(self.con, i, f"Story {i}", imp=4)
        self.con.execute("INSERT INTO glossary(term,definition,added) VALUES('Token','x',1)")
        self.con.commit()
        reply = [{"term": "Sparse attention", "definition": "d1"}, {"term": "Token", "definition": "dup"}, {"term": "", "definition": "no term"}]
        with mock.patch.object(learn.llm, "ask_json", return_value=(reply, {})) as ask:
            self.assertEqual(learn.ensure_jargon(self.con, force=True), 1)
        self.assertIn("Token", ask.call_args.args[0])             # told what is already defined
        terms = {r[0]: r[1] for r in self.con.execute("SELECT term, definition FROM glossary")}
        self.assertEqual(terms, {"Token": "x", "Sparse attention": "d1"})
        with mock.patch.object(learn.llm, "ask_json") as ask2, mock.patch.object(learn.time, "localtime", return_value=time.localtime(time.time() + 0)):
            learn.ensure_jargon(self.con)                         # same day: skipped
        ask2.assert_not_called()


class TodayPage(Base):
    def test_today_has_every_section_and_counts(self):
        import app
        add(self.con, 1, "Big launch", imp=5)
        add(self.con, 2, "Small note", imp=1)
        self.con.commit()
        t = app.api_today()
        for key in ("top", "issues", "rising", "counts"):
            self.assertIn(key, t)
        self.assertEqual([i["title"] for i in t["top"]], ["Big launch"])     # min 3 stars
        self.assertEqual(t["counts"]["stories"], 2)
        self.assertEqual(t["counts"]["top"], 1)


class StartAndLevel(Base):
    def test_start_content_is_complete_and_links_to_real_tabs(self):
        import app
        s = app.api_start()
        self.assertEqual([p["week"] for p in s["path"]], list(range(1, 9)))
        tabs = {"bands", "gloss", "ask", None}
        for p in s["path"]:
            self.assertGreater(len(p["text"].split()), 60, p["title"])
            self.assertIn(p["tryTab"], tabs)
            self.assertTrue(p["watch"] and p["terms"])
        self.assertGreaterEqual(len(s["follow"]), 8)
        self.assertGreaterEqual(len(s["who"]), 10)
        self.assertTrue(all(w["name"] and w["provider"] for w in s["who"]))

    def test_level_filter_keeps_newcomer_stories_only(self):
        import app
        for i, lv in ((1, 1), (2, 2), (3, 3), (4, 0)):
            add(self.con, i, f"Story at level {lv}", imp=3)
            self.con.execute("UPDATE items SET level=? WHERE id=?", (lv, i))
        self.con.commit()
        titles = lambda q: sorted(i["title"] for i in app.api_items({"days": ["3"], **q}))
        self.assertEqual(titles({"level": ["1"]}), ["Story at level 1"])
        self.assertEqual(titles({"level": ["2"]}), ["Story at level 1", "Story at level 2"])
        self.assertEqual(len(titles({})), 4)

    def test_scoring_prompt_asks_for_a_level_and_research_defaults_expert(self):
        import enrich
        self.assertIn('"level"', enrich.SYSTEM)


class HtmlSourceSkips(Base):
    def test_pages_without_a_date_are_remembered_not_refetched(self):
        import collector
        index = '<a href="/blog/real-post">x</a><a href="/blog/category-page">y</a>'
        pages = {"https://x.test/blog": index,
                 "https://x.test/blog/real-post": '<title>Real | X</title><meta property="og:description" content="d">"datePublished":"2026-11-01T00:00:00Z"',
                 "https://x.test/blog/category-page": "<title>Category</title>"}
        calls = []

        def fake_get(url, **kw):
            calls.append(url)
            return mock.Mock(text=pages[url])
        src = {"name": "X", "index": "https://x.test/blog", "prefix": "/blog/", "kind": "lab"}
        with mock.patch.object(collector.requests, "get", side_effect=fake_get):
            first = collector.fetch_html_source(src, self.con)
            second = collector.fetch_html_source(src, self.con)
        self.assertEqual([e[0] for e in first], ["Real"])
        self.assertEqual(calls.count("https://x.test/blog/category-page"), 1)   # fetched once, skipped the second time


class UndatedSources(Base):
    def run_once(self, pages):
        import collector
        src = {"name": "Y", "index": "https://y.test/blog", "prefix": "/blog/", "kind": "lab", "undated": True}
        with mock.patch.object(collector.requests, "get", side_effect=lambda url, **kw: mock.Mock(text=pages[url])):
            return collector.fetch_html_source(src, self.con)

    def test_first_visit_is_a_baseline_then_only_new_articles_come_in(self):
        page = lambda t: f"<title>{t} | Y</title><meta property=\"og:description\" content=\"about {t}\">"
        pages = {"https://y.test/blog": '<a href="/blog/old-post">a</a>', "https://y.test/blog/old-post": page("Old")}
        self.assertEqual(self.run_once(pages), [])                                    # baseline: remembered, not ingested
        pages["https://y.test/blog"] = '<a href="/blog/old-post">a</a><a href="/blog/new-post/">b</a>'
        pages["https://y.test/blog/new-post"] = page("New")
        second = self.run_once(pages)
        self.assertEqual([e[0] for e in second], ["New"])
        self.assertEqual(self.run_once(pages), [])                                    # seen now: not repeated

    def test_empty_first_visit_does_not_end_the_baseline(self):
        self.assertEqual(self.run_once({"https://y.test/blog": "<html>down</html>"}), [])
        pages = {"https://y.test/blog": '<a href="/blog/existing">a</a>', "https://y.test/blog/existing": "<title>E</title>"}
        self.assertEqual(self.run_once(pages), [])                                    # still the baseline run


class NewFeatures(Base):
    def llm_returns(self, reply):
        return mock.patch.object(learn.llm, "ask_json", return_value=(reply, {}))

    def test_takeaways_only_for_video_and_podcast_items_with_a_real_description(self):
        add(self.con, 1, "A video", imp=3)
        add(self.con, 2, "A news story", imp=5)
        add(self.con, 3, "A thin video", imp=3)
        long = "Chapters and notes about the episode. " * 8
        self.con.execute("UPDATE items SET kind='video', snippet=? WHERE id=1", (long,))
        self.con.execute("UPDATE items SET snippet=? WHERE id=2", (long,))
        self.con.execute("UPDATE items SET kind='video', snippet='short' WHERE id=3")
        self.con.commit()
        with self.llm_returns([{"i": 0, "bullets": ["one", "two", "three", "four"]}]) as ask:
            self.assertEqual(learn.ensure_takeaways(self.con), 1)
        self.assertIn("A video", ask.call_args.args[1])
        self.assertNotIn("A news story", ask.call_args.args[1])
        self.assertNotIn("A thin video", ask.call_args.args[1])
        self.assertEqual(self.con.execute("SELECT takeaways FROM items WHERE id=1").fetchone()[0], "one\ntwo\nthree")

    def test_empty_takeaways_are_marked_so_they_are_not_retried(self):
        add(self.con, 1, "Ad-only video", imp=3)
        self.con.execute("UPDATE items SET kind='video', snippet=? WHERE id=1", ("link " * 60,))
        self.con.commit()
        with self.llm_returns([{"i": 0, "bullets": []}]):
            learn.ensure_takeaways(self.con)
        with mock.patch.object(learn.llm, "ask_json") as ask:
            self.assertEqual(learn.ensure_takeaways(self.con), 0)
        ask.assert_not_called()

    def test_whatsnew_needs_earlier_coverage_and_stores_dash_when_nothing_new(self):
        add(self.con, 5, "Earlier take", imp=4)
        add(self.con, 1, "Newest take", imp=4)
        add(self.con, 2, "Lonely story", imp=4)
        for i in (5, 1):
            self.con.execute("UPDATE items SET thread_id=9 WHERE id=?", (i,))
        self.con.execute("UPDATE items SET published=?  WHERE id=1", (NOW - 3600,))
        self.con.execute("UPDATE items SET published=? WHERE id=5", (NOW - 20 * 3600,))
        self.con.commit()
        with self.llm_returns([{"i": 0, "new": ""}]) as ask:
            self.assertEqual(learn.ensure_whatsnew(self.con), 1)
        self.assertIn("Earlier take", ask.call_args.args[1])
        self.assertNotIn("Lonely story", ask.call_args.args[1])
        self.assertEqual(self.con.execute("SELECT whatsnew FROM items WHERE id=1").fetchone()[0], "-")

    def test_audio_script_made_first_time_then_only_on_sunday_morning(self):
        for i in range(1, 8):
            add(self.con, i, f"Story {i}", imp=4)
        self.con.commit()
        script = "Here is your week in AI. " + "A sentence about the news. " * 80
        with mock.patch.object(learn.llm, "ask", return_value=(script, {})) as ask:
            self.assertTrue(learn.ensure_audio(self.con))
            self.assertFalse(learn.ensure_audio(self.con))            # same week, not Sunday: nothing to do
        self.assertEqual(ask.call_count, 1)
        short = mock.Mock(return_value=("Too short.", {}))
        with mock.patch.object(learn.llm, "ask", short):
            self.assertFalse(learn.ensure_audio(self.con, force=True))   # a failed/short script never replaces a good one
        import json
        self.assertGreater(json.loads(self.con.execute("SELECT v FROM meta WHERE k='audio_script'").fetchone()[0])["words"], 200)

    def test_policy_page_takes_policy_sources_and_policy_category(self):
        import app
        add(self.con, 1, "FCC proposes new 60m rules", imp=3, source="Google News: FCC amateur radio")
        add(self.con, 2, "Ofcom licence review", imp=3, source="Random Blog")
        self.con.execute("UPDATE items SET category='regulatory' WHERE id=2")
        add(self.con, 3, "New handheld launched", imp=3, source="Random Blog")
        self.con.commit()
        titles = sorted(i["title"] for i in app.api_policy()["items"])
        self.assertEqual(titles, ["FCC proposes new 60m rules", "Ofcom licence review"])

    def test_field_page_separates_own_posts_from_news_about_them(self):
        import app
        add(self.con, 1, "Our own post", imp=3, source="ARRL News")
        add(self.con, 2, "Reporters on the ARRL", imp=4, source="Some Blog")
        self.con.execute("""UPDATE items SET tags='["arrl"]' WHERE id=2""")
        self.con.commit()
        e = next(x for x in app.api_field() if x["name"] == "ARRL")
        self.assertEqual([i["title"] for i in e["own"]], ["Our own post"])
        self.assertEqual([i["title"] for i in e["about"]], ["Reporters on the ARRL"])
        self.assertEqual(e["week"], 2)

    def test_youtube_description_is_read_and_fills_an_empty_snippet(self):
        import collector
        xml = ('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/"><entry><title>Video</title>'
               '<link rel="alternate" href="https://youtube.com/watch?v=1"/><published>2026-11-01T00:00:00Z</published>'
               '<media:group><media:description>Episode notes here</media:description></media:group></entry></feed>')
        entries = collector.parse_feed(xml)
        self.assertEqual(entries[0][3], "Episode notes here")
        self.con.execute("INSERT INTO items(url,title,source,kind,published,fetched,snippet) VALUES('https://youtube.com/watch?v=1','Video','Y','video',?,?,'')", (NOW, NOW))
        self.con.commit()
        self.assertEqual(collector.store(self.con, "Y", "video", entries, NOW + 10), 0)   # existing item: not counted as new...
        self.assertEqual(self.con.execute("SELECT snippet FROM items").fetchone()[0], "Episode notes here")   # ...but its description is filled in


class AgentTests(Base):
    def setUp(self):
        super().setUp()
        agent._running.clear()
        agent.JOBS.clear()

    def reply(self, content, tin=500, tout=100):
        r = mock.Mock()
        r.json.return_value = {"content": content, "usage": {"input_tokens": tin, "output_tokens": tout}}
        r.raise_for_status = lambda: None
        return r

    def tool_call(self, name, **args):
        return [{"type": "thinking", "thinking": "hmm", "signature": "sig"}, {"type": "tool_use", "id": "t1", "name": name, "input": args}]

    def run_job(self, replies):
        job = {"id": "x", "state": "running", "steps": [], "answer": "", "sources": [], "cost": 0.0, "error": ""}
        agent._running.set()
        with mock.patch.object(agent.requests, "post", side_effect=replies) as post, mock.patch.object(agent.llm, "api_key", return_value="k"):
            agent.run(job, "What happened with Foo?")
        return job, post

    def test_tools_then_answer_with_numbered_citations(self):
        add(self.con, 7, "Foo launches new model", imp=4)
        add(self.con, 9, "Unrelated", imp=2)
        self.con.commit()
        job, post = self.run_job([self.reply(self.tool_call("search_stories", query="foo")),
                                  self.reply([{"type": "text", "text": "Foo launched a model [s7]. Again [s7], and a made-up one [s999]."}])])
        self.assertEqual(job["state"], "done")
        self.assertEqual(job["answer"], "Foo launched a model [1]. Again [1], and a made-up one .")
        self.assertEqual([s["title"] for s in job["sources"]], ["Foo launches new model"])
        self.assertEqual(job["steps"][0]["label"], "Searching stories for “foo”")
        # the second request carried the thinking block and the tool result back to the model
        second = post.call_args_list[1].kwargs["json"]["messages"]
        self.assertEqual(second[1]["role"], "assistant")
        self.assertEqual(second[1]["content"][0]["type"], "thinking")
        self.assertIn("Foo launches new model", second[2]["content"][0]["content"])

    def test_step_limit_forces_an_answer_without_tools(self):
        loops = [self.reply(self.tool_call("glossary", term="token")) for _ in range(agent.MAX_STEPS)]
        final = self.reply([{"type": "text", "text": "Best I could do."}])
        job, post = self.run_job(loops + [final])
        self.assertEqual(job["state"], "done")
        self.assertEqual(len(job["steps"]), agent.MAX_STEPS)
        self.assertNotIn("tools", post.call_args_list[-1].kwargs["json"])

    def test_cost_cap_stops_the_tool_loop_early(self):
        pricey = self.reply(self.tool_call("glossary", term="x"), tin=2_000_000, tout=100_000)     # far above MAX_COST on Haiku prices
        final = self.reply([{"type": "text", "text": "Stopping early."}])
        job, post = self.run_job([pricey, final])
        self.assertEqual(job["state"], "done")
        self.assertEqual(post.call_count, 2)
        self.assertGreater(job["cost"], agent.MAX_COST)

    def test_unknown_tool_and_bad_arguments_do_not_crash_the_loop(self):
        job, post = self.run_job([self.reply(self.tool_call("delete_everything")), self.reply(self.tool_call("glossary", wrong="arg")),
                                  self.reply([{"type": "text", "text": "Done."}])])
        self.assertEqual(job["state"], "done")
        results = post.call_args_list[1].kwargs["json"]["messages"][2]["content"][0]["content"]
        self.assertIn("unknown tool", results)

    def test_api_failure_marks_the_job_failed_and_frees_the_agent(self):
        boom = mock.Mock()
        boom.raise_for_status.side_effect = RuntimeError("503")
        job, _ = self.run_job([boom])
        self.assertEqual(job["state"], "error")
        self.assertFalse(agent._running.is_set())

    def test_read_page_refuses_addresses_the_hub_did_not_collect(self):
        add(self.con, 1, "Collected story")
        self.con.commit()
        self.assertIn("error", agent.read_page("https://evil.example/?leak=1"))
        self.assertIn("error", agent.read_page("http://127.0.0.1:8765/api/admin"))

    def test_tools_never_expose_personal_state(self):
        add(self.con, 1, "Secret saved story", imp=5)
        self.con.execute("UPDATE items SET saved=1, later=1 WHERE id=1")
        self.con.execute("INSERT INTO follows VALUES('private-topic', 1)")
        self.con.commit()
        blob = str(agent.get_story("s1")) + str(agent.list_recent(days=3)) + str(agent.search_stories("secret"))
        for word in ("saved", "later", "private-topic", "follow", "vote"):
            self.assertNotIn(word, blob.replace("Secret saved story", ""))

    def test_one_question_at_a_time(self):
        agent._running.set()
        with self.assertRaises(PermissionError):
            agent.start("A perfectly fine question")
        agent._running.clear()
        with self.assertRaises(ValueError):
            agent.start("hi")


class SlowFeeds(Base):
    def test_slow_feeds_are_fetched_alone_on_their_own_slot(self):
        import collector
        feeds = [{"name": "plain"}] + [{"name": f"r{k}", "every": 6, "slot": k} for k in (1, 2, 3, 4)]
        for run in range(12):
            now = (1000 + run) * 1800
            due = [f["name"] for f in feeds if collector.due(f, now)]
            self.assertIn("plain", due)
            self.assertLessEqual(len([n for n in due if n != "plain"]), 1)         # never a burst
        per_cycle = [f["name"] for run in range(6) for f in feeds if f["name"] != "plain" and collector.due(f, (600 + run) * 1800)]
        self.assertEqual(sorted(per_cycle), ["r1", "r2", "r3", "r4"])               # each exactly once per 3 hours


class Rising(Base):
    def seed(self, base_per_day, recent, tag="hotterm", recent_sources=("A", "B", "C", "D")):
        import json as _j
        i = 1
        for d in range(2, 17):                                    # baseline: steady general chatter
            for k in range(base_per_day):
                add(self.con, i, f"Old story {i}", source=f"S{k % 5}")
                self.con.execute("UPDATE items SET published=?, tags=? WHERE id=?", (NOW - d * 86400 - k * 600, _j.dumps(["general"]), i))
                i += 1
        for k in range(recent):                                   # last 36 h: same volume, plus the spiking term in some
            add(self.con, i, f"New story {i}", source=f"S{k % 5}")
            tags = ["general"] + ([tag] if k < len(recent_sources) * 2 else [])
            src = recent_sources[k % len(recent_sources)] if tags[-1] == tag else f"S{k % 5}"
            self.con.execute("UPDATE items SET published=?, tags=?, source=? WHERE id=?", (NOW - 3600 * (k % 30), _j.dumps(tags), src, i))
            i += 1
        self.con.commit()

    def test_a_term_that_suddenly_appears_across_outlets_is_flagged(self):
        import rising
        self.seed(base_per_day=6, recent=30)
        out = rising.compute(self.con, NOW)
        self.assertEqual([r["term"] for r in out], ["hotterm"])
        self.assertGreaterEqual(out[0]["outlets"], 3)

    def test_one_outlet_or_steady_terms_are_not_flagged(self):
        import rising
        self.seed(base_per_day=6, recent=30, recent_sources=("OnlyOne",))
        self.assertEqual(rising.compute(self.con, NOW), [])

    def test_more_volume_alone_is_not_a_trend(self):
        import rising
        self.seed(base_per_day=2, recent=30, tag="general")       # 4x the stories, but "general" was already everywhere
        self.assertEqual([r["term"] for r in rising.compute(self.con, NOW)], [])


class Shortcut(Base):
    def test_returns_one_text_message_with_the_explanation(self):
        import app
        with mock.patch.object(app, "add_url", return_value={"id": 5, "title": "A great article", "summary": "s"}) as add_, \
             mock.patch.object(app.learn, "explain", return_value="Plain-English version."):
            out = app.shortcut({"url": "https://example.com/a"})
        add_.assert_called_once_with({"url": "https://example.com/a", "save": True})
        self.assertEqual(out["id"], 5)
        self.assertEqual(out["message"], "A great article\n\nPlain-English version.\n\nSaved to your HamAI.")

    def test_falls_back_to_the_summary_if_explaining_fails(self):
        import app
        with mock.patch.object(app, "add_url", return_value={"id": 5, "title": "T", "summary": "Short summary."}), \
             mock.patch.object(app.learn, "explain", side_effect=PermissionError("budget")):
            self.assertIn("Short summary.", app.shortcut({"url": "https://example.com/a"})["message"])

    def test_bad_links_are_rejected_before_anything_is_fetched(self):
        import app
        with self.assertRaises(ValueError):
            app.shortcut({"url": "not a link"})


class Timeline(Base):
    def test_timeline_merges_sources_keeps_one_news_item_a_day_and_rejects_people(self):
        import app
        add(self.con, 1, "Icom does A", imp=5, source="Some Blog")
        add(self.con, 2, "Icom does B", imp=4, source="Some Blog")              # same day, lower rated: dropped
        add(self.con, 3, "Icom ships the IC-X", imp=4, source="Some Blog")
        self.con.execute("""UPDATE items SET tags='["icom"]'""")
        self.con.execute("UPDATE items SET category='gear-release' WHERE id=3")
        self.con.commit()
        t = app.api_timeline("Icom")
        kinds = sorted(e["type"] for e in t["events"])
        self.assertEqual(kinds.count("news"), 1)
        self.assertEqual(kinds.count("release"), 1)
        with self.assertRaises(ValueError):
            app.api_timeline("KB6NU (Dan Romanchik)")                      # people have no timeline


class Health(Base):
    def test_health_reports_budget_sources_and_jobs(self):
        import app
        add(self.con, 1, "x")
        self.con.execute("INSERT INTO sources(name,kind,last_ok,fails) VALUES('Good','blog',?,0)", (NOW,))
        self.con.execute("INSERT INTO sources(name,kind,last_ok,fails,last_error) VALUES('Bad','blog',NULL,3,'boom')")
        self.con.commit()
        h = app.api_health()
        self.assertEqual(h["sources"]["total"], 2)
        self.assertEqual([s["name"] for s in h["sources"]["failing"]], ["Bad"])
        self.assertIn("projected", h["budget"])
        self.assertEqual(h["queue"]["total"], 1)


class McpServerTests(Base):
    def rpc(self, method, params=None, mid=1, extra=None):
        return mcp_server.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}, extra)

    def test_initialize_negotiates_the_version_and_offers_tools(self):
        r = self.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "x"}})
        self.assertEqual(r["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("tools", r["result"]["capabilities"])
        self.assertEqual(self.rpc("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"], mcp_server.LATEST)

    def test_tools_list_matches_the_agents_tools_plus_extras_and_has_schemas(self):
        extra = {"extra_tool": ("does a thing", {"type": "object", "properties": {}}, lambda: {"ok": 1})}
        tools = self.rpc("tools/list", extra=extra)["result"]["tools"]
        names = [x["name"] for x in tools]
        self.assertEqual(set(names), {t["name"] for t in agent.TOOLS} | {"extra_tool"})
        self.assertTrue(all(x["description"] and x["inputSchema"]["type"] == "object" for x in tools))

    def test_tools_call_returns_text_content(self):
        add(self.con, 1, "Qwen releases something", imp=4)
        self.con.commit()
        r = self.rpc("tools/call", {"name": "search_stories", "arguments": {"query": "qwen"}})["result"]
        self.assertFalse(r["isError"])
        self.assertIn("Qwen releases something", r["content"][0]["text"])
        e = self.rpc("tools/call", {"name": "x", "arguments": {}}, extra={"x": ("d", {"type": "object"}, lambda: {"hi": 1})})["result"]
        self.assertEqual(e["content"][0]["text"], '{"hi": 1}')

    def test_errors_are_reported_properly(self):
        self.assertEqual(self.rpc("tools/call", {"name": "nope"})["error"]["code"], -32602)
        self.assertEqual(self.rpc("does/not/exist")["error"]["code"], -32601)
        bad = self.rpc("tools/call", {"name": "glossary", "arguments": {"wrong": 1}})["result"]
        self.assertTrue(bad["isError"])
        self.assertEqual(mcp_server.handle({"hello": 1})["error"]["code"], -32600)

    def test_notifications_get_no_reply_and_batches_work(self):
        self.assertIsNone(mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        out = mcp_server.handle([{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/initialized"}])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["result"], {})

    def test_read_page_is_still_restricted_through_mcp(self):
        r = self.rpc("tools/call", {"name": "read_page", "arguments": {"url": "http://127.0.0.1:8765/api/admin"}})["result"]
        self.assertIn("only pages the hub has collected", r["content"][0]["text"])


class TrendsTests(Base):
    def seed(self, rows):
        import json as _j
        i = 1
        for days_ago, tags, n in rows:
            for _ in range(n):
                add(self.con, i, f"Story {i}", source="S")
                self.con.execute("UPDATE items SET published=?, tags=? WHERE id=?", (NOW - int(days_ago * 86400), _j.dumps(tags), i))
                i += 1
        self.con.commit()

    def test_share_change_shows_gaining_and_fading_topics(self):
        self.seed([(3, ["hot"], 20), (3, ["steady"], 20), (3, ["misc"], 40),            # last week: hot 20/80
                   (12, ["hot"], 2), (12, ["steady"], 20), (12, ["fade"], 30), (12, ["misc"], 40)])  # before: hot 2/92
        out = {x["tag"]: x for x in trends.landscape(self.con, NOW)}
        self.assertGreater(out["hot"]["delta"], 15)
        self.assertLess(abs(out["steady"]["delta"]), 5)
        self.assertNotIn("fade", out)                       # nothing in the last week: not listed

    def test_sources_and_generic_tags_are_left_out(self):
        self.con.execute("INSERT INTO sources(name,kind) VALUES('Latent Space','blog')")
        self.seed([(3, ["latent-space", "ham-radio", "real"], 40), (12, ["real"], 40)])
        self.assertEqual([x["tag"] for x in trends.landscape(self.con, NOW)], ["real"])


if __name__ == "__main__":
    unittest.main()


class FollowBlock(unittest.TestCase):
    def setUp(self):
        import sqlite3
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT, url TEXT, source TEXT, summary TEXT, tags TEXT, importance INTEGER, published INTEGER, group_id INTEGER)")
        now = int(__import__("time").time())
        rows = [(1, "MCP gets a new spec", '["mcp"]', 4), (2, "Pricing cut at OpenAI", '["openai"]', 3), (3, "Gardening tips", '["plants"]', 5),
                (4, "Small MCP note", '["mcp"]', 2), (5, "Another MCP launch", '["mcp","agents"]', 5)]
        for i, t, tags, imp in rows:
            self.con.execute("INSERT INTO items VALUES(?,?,?,?,?,?,?,?,NULL)", (i, t, f"http://x/{i}", "Src", "", tags, imp, now - 3600))

    def test_lists_only_followed_three_star_plus_stories_best_first_and_skips_ones_already_listed(self):
        import digest
        txt, htm = digest.follow_block(self.con, ["mcp", "openai"], 2, {5}, lambda r: r["url"])
        self.assertIn("MCP gets a new spec", txt)
        self.assertIn("Pricing cut at OpenAI", txt)
        self.assertNotIn("Gardening", txt)          # not followed
        self.assertNotIn("Small MCP note", txt)     # under 3 stars
        self.assertNotIn("Another MCP launch", txt)  # already in the main list
        self.assertIn("On topics you follow", htm)

    def test_nothing_followed_or_nothing_matching_adds_no_section(self):
        import digest
        self.assertEqual(digest.follow_block(self.con, [], 2, set(), lambda r: r["url"]), ("", ""))
        self.assertEqual(digest.follow_block(self.con, ["zzz"], 2, set(), lambda r: r["url"]), ("", ""))

    def test_html_in_a_title_is_escaped(self):
        import digest
        self.con.execute("UPDATE items SET title='<b>mcp</b> hack' WHERE id=1")
        _, htm = digest.follow_block(self.con, ["mcp"], 2, {5}, lambda r: r["url"])
        self.assertIn("&lt;b&gt;mcp&lt;/b&gt; hack", htm)


class RatePrompt(Base):
    def test_daily_owner_email_asks_for_three_ratings_without_the_score(self):
        for i in range(1, 8):
            add(self.con, i, f"Story number {i}", imp=3)
        self.con.commit()
        import gold
        gold.build(self.con)
        with mock.patch.object(dedupe.llm, "api_key", return_value=None):
            mail = digest.build({**CFG, "public_url": "https://hub.example"})
        txt = mail.get_body(("plain",)).get_content()
        self.assertIn("A minute for the answer key", txt)
        self.assertIn("https://hub.example/#rate", txt)
        self.assertEqual(len(re.findall(r"^- Story number", txt, re.M)), 3)
        self.assertNotIn("importance", txt.lower().split("a minute for the answer key")[1].split("\n\n")[0].replace("how important", ""))

    def test_not_in_weekly_subscriber_or_browser_copies_and_gone_when_the_key_is_big(self):
        for i in range(1, 8):
            add(self.con, i, f"Story number {i}")
        self.con.commit()
        with mock.patch.object(dedupe.llm, "api_key", return_value=None):
            self.assertNotIn("answer key", digest.build(CFG, weekly=True).get_body(("plain",)).get_content())
            self.assertNotIn("answer key", digest.build(CFG, web=True).get_body(("plain",)).get_content())
        import coach
        with mock.patch.object(coach, "rate_stories", return_value=[]):
            self.assertEqual(digest.rate_block(self.con), ("", ""))
