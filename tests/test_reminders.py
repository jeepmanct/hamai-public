"""reminders.py: which followed contests / DXpeditions are announced, offline."""
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import reminders

NOW = datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc)
DATA = {
    "contests": [
        {"name": "CQ WW CW", "when": "w", "start": "2026-11-20T19:00Z", "end": "2026-11-22T19:00Z", "note": "", "live": False, "url": "u1"},
        {"name": "CQ WW CW later", "when": "w", "start": "2026-11-20T23:00Z", "end": "2026-11-22T19:00Z", "note": "", "live": False, "url": "u2"},
        {"name": "ARRL Sweepstakes", "when": "w", "start": "2026-11-20T10:00Z", "end": "2026-11-21T10:00Z", "note": "", "live": True, "url": "u3"},
    ],
    "dxpeditions": [
        {"call": "VP8THW", "where": "Falkland Is", "start": "2026-11-21", "end": "2027-01-02", "dates": "d", "qsl": "LoTW", "info": "80-10m", "url": "x", "live": False},
        {"call": "3Y0L", "where": "Peter I", "start": "2027-02-01", "end": "2027-02-28", "dates": "d", "qsl": "", "info": "", "url": "y", "live": False},
    ],
}


class Due(unittest.TestCase):
    def test_nothing_without_follows(self):
        self.assertEqual(reminders.due(DATA, [], NOW), [])

    def test_contest_soon_or_live_only(self):
        keys = [k for k, *_ in reminders.due(DATA, ["cq ww", "sweepstakes"], NOW)]
        self.assertEqual(keys, ["onair:c:CQ WW CW:2026-11-20T19:00Z", "onair:c:ARRL Sweepstakes:2026-11-20T10:00Z"])   # 5 h away is too early

    def test_dxpedition_day_before(self):
        got = reminders.due(DATA, ["VP8", "3Y0L"], NOW)
        self.assertEqual([k for k, *_ in got], ["onair:d:VP8THW:2026-11-21"])   # Peter I is months away
        self.assertIn("QSL via LoTW", got[0][2])


if __name__ == "__main__":
    unittest.main()
