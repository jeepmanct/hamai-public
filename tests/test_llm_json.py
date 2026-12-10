import unittest
from unittest import mock

import llm


def fake_ask(replies):
    """Stand in for llm.ask: replies = [(text, stop_reason)], returns them in order and records the max_tokens it was called with."""
    calls = []

    def ask(system, user, **kw):
        calls.append(kw.get("max_tokens"))
        text, stop = replies[min(len(calls) - 1, len(replies) - 1)]
        return text, {"stop_reason": stop}
    ask.calls = calls
    return ask


CUT = '[{"i": 1, "name": "Foo"}, {"i": 2, "name": "Bar"}, {"i": 3, "na'
FULL = '[{"i": 1, "name": "Foo"}, {"i": 2, "name": "Bar"}, {"i": 3, "name": "Baz"}]'


class AskJson(unittest.TestCase):
    def run_it(self, replies, **kw):
        a = fake_ask(replies)
        with mock.patch.object(llm, "ask", a):
            return llm.ask_json("s", "u", max_tokens=2500, **kw)[0], a.calls

    def test_clean_reply_is_one_call(self):
        out, calls = self.run_it([(FULL, "end_turn")])
        self.assertEqual(len(out), 3)
        self.assertEqual(calls, [2500])

    def test_cut_off_reply_retries_with_more_room(self):
        out, calls = self.run_it([(CUT, "max_tokens"), (FULL, "end_turn")])
        self.assertEqual(len(out), 3)
        self.assertEqual(calls, [2500, 5000])

    def test_retry_room_is_capped(self):
        a = fake_ask([(CUT, "max_tokens"), (FULL, "end_turn")])
        with mock.patch.object(llm, "ask", a):
            llm.ask_json("s", "u", max_tokens=6000)
        self.assertEqual(a.calls, [6000, 8000])

    def test_partial_keeps_complete_items_without_a_second_call(self):
        out, calls = self.run_it([(CUT, "max_tokens")], partial=True)
        self.assertEqual([o["name"] for o in out], ["Foo", "Bar"])
        self.assertEqual(calls, [2500])

    def test_malformed_but_not_cut_off_retries_at_same_size(self):
        out, calls = self.run_it([('[{"i": 1 "name": "x"}]', "end_turn"), (FULL, "end_turn")])
        self.assertEqual(len(out), 3)
        self.assertEqual(calls, [2500, 2500])

    def test_still_bad_after_the_retry_raises(self):
        a = fake_ask([(CUT, "max_tokens")])
        with mock.patch.object(llm, "ask", a), self.assertRaises(ValueError):
            llm.ask_json("s", "u", max_tokens=2500)
        self.assertEqual(len(a.calls), 2)

    def test_complete_items(self):
        self.assertIsNone(llm.complete_items("no array here"))
        self.assertIsNone(llm.complete_items('[{"i": 1, "na'))
        self.assertEqual(llm.complete_items('Here: [{"a": 1},\n {"a": 2}, {"a'), [{"a": 1}, {"a": 2}])


if __name__ == "__main__":
    unittest.main()
