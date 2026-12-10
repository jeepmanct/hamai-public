import unittest

import rank


def it(id, title, thread=None, source="S"):
    return {"id": id, "title": title, "thread_id": thread, "source": source, "url": f"http://x/{id}"}


class OnePerEvent(unittest.TestCase):
    def test_same_thread_shown_once(self):
        got, hidden = rank.one_per_event([it(1, "Anthropic IPO price range set", 7), it(2, "Filing misstep adds drama", 7), it(3, "Nvidia probe")], 10)
        self.assertEqual([i["id"] for i in got], [1, 3])
        self.assertEqual(hidden, 1)
        self.assertEqual(got[0]["event_n"], 2)
        self.assertEqual(got[0]["also"][0]["url"], "http://x/2")

    def test_near_identical_headlines_collapse(self):
        got, _ = rank.one_per_event([it(1, "Gemini 4 Carbon is now available"), it(2, "Google's Gemini 4 Carbon is now widely available around the world")], 10)
        self.assertEqual(len(got), 1)

    def test_different_events_kept_and_limit_applies(self):
        names = ["Nvidia chip export", "Gemini Carbon launch", "Mistral funding round", "Llama licence change"]
        got, _ = rank.one_per_event([it(i, n) for i, n in enumerate(names)], 3)
        self.assertEqual(len(got), 3)

    def test_keeps_best_ranked(self):
        got, _ = rank.one_per_event([it(1, "Claude Fable launch with coding gains", 5), it(2, "Another Fable view", 5)], 5)
        self.assertEqual(got[0]["id"], 1)


class ByMeaning(unittest.TestCase):
    def test_vectors_merge_differently_worded_copies(self):
        import numpy as np
        v = {1: np.array([1.0, 0.0], dtype=np.float32), 2: np.array([0.9, 0.436], dtype=np.float32), 3: np.array([0.0, 1.0], dtype=np.float32)}
        v = {k: x / np.linalg.norm(x) for k, x in v.items()}
        got, hidden = rank.one_per_event([it(1, "Anthropic raises IPO target"), it(2, "Roadshow begins for the AI lab"), it(3, "Nvidia boss summoned")], 10, v)
        self.assertEqual([i["id"] for i in got], [1, 3])
        self.assertEqual(hidden, 1)
