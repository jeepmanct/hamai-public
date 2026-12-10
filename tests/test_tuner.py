import unittest

import tune_sources as t


def r(n, hi, mid, avg, saved=0):
    return {"n": n, "hi": hi, "mid": mid, "avg": avg, "saved": saved}


class Tuner(unittest.TestCase):
    def test_early_mute_only_for_feeds_on_probation(self):
        row = r(7, 0, 0, 1.9)
        self.assertEqual(t.decide(row, "news", 0, 0, probation=True)[0], "muted")
        self.assertEqual(t.decide(row, "news", 0, 0, probation=False)[0], "")      # an older feed still needs 15 stories

    def test_early_mute_needs_real_evidence(self):
        self.assertEqual(t.decide(r(5, 0, 0, 1.5), "news", 0, 0, True)[0], "")      # too few stories
        self.assertEqual(t.decide(r(8, 1, 2, 2.0), "news", 0, 0, True)[0], "")      # has a 4-5 star story
        self.assertEqual(t.decide(r(8, 0, 3, 2.0), "news", 0, 0, True)[0], "")      # more than a quarter rated 3+
        self.assertEqual(t.decide(r(8, 0, 0, 1.9, saved=1), "news", 0, 0, True)[0], "")   # you saved one
        self.assertEqual(t.decide(r(8, 0, 0, 1.9), "news", 2, 0, True)[0], "")      # matches something you follow

    def test_labs_and_papers_are_never_muted(self):
        self.assertEqual(t.decide(r(30, 0, 0, 1.2), "lab", 0, 0, True)[0], "")
        self.assertEqual(t.decide(r(30, 0, 0, 1.2), "research", 0, 0, True)[0], "")

    def test_thresholds_are_for_the_rubric_scale(self):
        # an average of 2.5 is a poor source now (the typical story scores ~2.8) but would have been fine on the old 2.3 cut-off
        self.assertEqual(t.decide(r(20, 0, 3, 2.5), "news", 0, 0, False)[0], "muted")
        self.assertEqual(t.decide(r(20, 3, 12, 2.9), "news", 0, 0, False)[0], "")        # about average: left alone
        self.assertEqual(t.decide(r(20, 1, 8, 2.6), "news", 0, 0, False)[0], "muted")    # 5% rated 4-5 is under the 8% line
        self.assertEqual(t.decide(r(12, 5, 11, 3.6), "news", 0, 0, False)[0], "")        # 42% rated 4-5: not enough for a boost (50%)
        self.assertEqual(t.decide(r(12, 7, 12, 3.9), "news", 0, 0, False)[0], "boost")

    def test_noise_mute_from_removed_stories(self):
        self.assertEqual(t.decide(r(4, 0, 2, 2.5), "news", 0, 8, True)[0], "muted")   # 8 of 12 removed as not AI
        self.assertEqual(t.decide(r(9, 0, 3, 2.5), "news", 0, 3, True)[0], "")        # 25% removed: fine


if __name__ == "__main__":
    unittest.main()
