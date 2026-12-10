import unittest

import enrich

CFG = {"alert_min_importance": 5, "alert_new_sources_min": 4, "alert_new_sources_since": "2026-11-04"}


def story(imp, source="Some Feed", title="A story", tags="[]"):
    return {"importance": imp, "source": source, "title": title, "tags": tags}


class AlertRule(unittest.TestCase):
    def test_five_stars_always_alerts(self):
        self.assertTrue(enrich.alert_wanted(story(5), CFG, []))

    def test_four_stars_alert_only_from_watched_sources(self):
        watch = {"Bloomberg Technology"}
        self.assertTrue(enrich.alert_wanted(story(4, "Bloomberg Technology"), CFG, [], watch))
        self.assertFalse(enrich.alert_wanted(story(4, "Some Feed"), CFG, [], watch))
        self.assertFalse(enrich.alert_wanted(story(3, "Bloomberg Technology"), CFG, [], watch))

    def test_followed_topics_still_alert_from_four(self):
        self.assertTrue(enrich.alert_wanted(story(4, title="New Claude model"), CFG, ["claude"]))

    def test_turned_off_without_the_config_lines(self):
        self.assertEqual(enrich.watched_sources({}), set())
        self.assertEqual(enrich.watched_sources({"alert_new_sources_since": "2026-11-04"}), set())   # needs the min as well
        self.assertFalse(enrich.alert_wanted(story(4, "Bloomberg Technology"), {"alert_min_importance": 5}, [], {"Bloomberg Technology"}))


if __name__ == "__main__":
    unittest.main()


class StatusAndOriginal(unittest.TestCase):
    def test_status_is_made_safe(self):
        self.assertEqual(enrich.clean_status({"status": "Rumor"}, "news"), "rumor")
        self.assertEqual(enrich.clean_status({"status": "nonsense"}, "news"), "")
        self.assertEqual(enrich.clean_status({}, "news"), "")

    def test_lab_feeds_and_papers_are_primary_sources_unless_opinion(self):
        self.assertEqual(enrich.clean_status({"status": "reported"}, "lab"), "official")
        self.assertEqual(enrich.clean_status({"status": ""}, "research"), "official")
        self.assertEqual(enrich.clean_status({"status": "opinion"}, "lab"), "opinion")

    def test_reason_is_trimmed_and_capped(self):
        self.assertEqual(enrich.clean_reason({"reason": "  big release.\n"}), "big release")
        self.assertLessEqual(len(enrich.clean_reason({"reason": "x" * 500})), 90)

    def test_original_source_link(self):
        import app
        lab = {"title": "Launch post", "source": "OpenAI", "url": "https://o.example/a", "kind": "lab", "status": "official"}
        news = {"title": "Coverage", "source": "Verge", "url": "https://v.example/b", "kind": "news", "status": "reported"}
        self.assertEqual(app.pick_original([news, lab], "reported")["source"], "OpenAI")
        self.assertIsNone(app.pick_original([news], "reported"))
        self.assertIsNone(app.pick_original([lab], "official"))   # already the primary source


class OfficialMeansTheSourceItself(unittest.TestCase):
    def test_news_outlets_and_forums_are_never_official(self):
        self.assertEqual(enrich.clean_status({"status": "official"}, "news"), "reported")
        self.assertEqual(enrich.clean_status({"status": "official"}, "community"), "reported")

    def test_blogs_and_videos_can_be_official(self):
        self.assertEqual(enrich.clean_status({"status": "official"}, "blog"), "official")
        self.assertEqual(enrich.clean_status({"status": "official"}, "video"), "official")


class RubricIsInProduction(unittest.TestCase):
    def test_importance_is_defined_around_the_builder_reader(self):
        self.assertIn(enrich.IMPORTANCE_LINE, enrich.SYSTEM)
        self.assertIn("licensed amateur radio operator", enrich.SYSTEM)
        self.assertNotIn("major release or industry-shifting; 3 = notable", enrich.SYSTEM)

    def test_status_and_reason_are_still_requested(self):
        self.assertIn('"status"', enrich.SYSTEM)
        self.assertIn('"reason"', enrich.SYSTEM)


class PickAlertsTest(unittest.TestCase):
    def row(self, id, title, group=None, imp=5):
        return {"id": id, "group_id": group, "title": title, "importance": imp, "tags": "[]", "source": "X"}

    def test_one_push_per_group(self):
        c = [self.row(1, "Anthropic launches IPO roadshow"), self.row(2, "Anthropic IPO roadshow begins", group=1), self.row(3, "Gemini 4 Carbon released")]
        got = enrich.pick_alerts(c, 0, [], CFG, [], frozenset())
        self.assertEqual([r["id"] for r in got], [1, 3])

    def test_already_pushed_group_blocks_siblings(self):
        c = [self.row(2, "Totally different wording", group=1)]
        self.assertEqual(enrich.pick_alerts(c, 0, [(1, "Anthropic IPO")], CFG, [], frozenset()), [])

    def test_ungrouped_near_duplicate_title(self):
        c = [self.row(5, "Anthropic launches its IPO roadshow selling shares")]
        self.assertEqual(enrich.pick_alerts(c, 0, [(9, "Anthropic launches IPO roadshow, selling shares")], CFG, [], frozenset()), [])

    def test_daily_budget(self):
        names = ["Nvidia chip export", "Gemini Carbon launch", "Mistral funding round", "Llama licence change", "DeepSeek pricing cut", "OpenAI device reveal"]
        c = [self.row(i, n) for i, n in enumerate(names)]
        self.assertEqual(len(enrich.pick_alerts(c, 6, [], dict(CFG, alert_daily_max=8), [], frozenset())), 2)
        self.assertEqual(enrich.pick_alerts(c, 8, [], dict(CFG, alert_daily_max=8), [], frozenset()), [])

    def test_short_title_vs_long_title(self):
        c = [self.row(7, "Google's Gemini 4 Carbon is now widely available around the world")]
        self.assertEqual(enrich.pick_alerts(c, 0, [(9, "Gemini 4 Carbon is now available")], CFG, [], frozenset()), [])

    def test_different_stories_sharing_a_name_still_push(self):
        c = [self.row(8, "Anthropic sets IPO price range for Claude maker")]
        self.assertEqual(len(enrich.pick_alerts(c, 0, [(9, "Anthropic launches Claude Fable 5.2 model")], CFG, [], frozenset())), 1)
