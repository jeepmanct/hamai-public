"""local.py offline: ctares.org status line, NWS alerts JSON, net schedule expansion; collector's per-feed skip regex."""
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import collector
import local

PAGE = "<html><head><title>Connecticut Amateur Radio Emergency Service &#8211; Current status: Level 0 &#8211; Inactive</title></head><body>x</body></html>"
EVENTS = [
    {"name": "Region 1 net", "start": "20261110T200000", "mins": 30, "rrule": "FREQ=WEEKLY;BYDAY=TU", "where": "N1LLL"},
    {"name": "Red Cross HF", "start": "20261202T200000", "mins": 60, "rrule": "FREQ=MONTHLY;BYDAY=1WE", "where": "3.915"},
    {"name": "GBARC meeting", "start": "20261112T190000", "mins": 90, "rrule": "FREQ=MONTHLY;BYDAY=2TH", "where": "EOC"},
    {"name": "Broken", "start": "soon", "rrule": "FREQ=WEEKLY;BYDAY=MO"},
]


class Local(unittest.TestCase):
    def test_level(self):
        self.assertEqual(local.parse_level(PAGE), "Level 0 – Inactive")
        self.assertEqual(local.parse_level("<title>CT ARES</title>"), "")

    def test_alerts(self):
        d = {"features": [{"properties": {"event": "Winter Storm Warning", "headline": "until 6 PM", "severity": "Severe", "ends": "2026-11-18T18:00:00-05:00"}}]}
        a = local.parse_alerts(d)
        self.assertEqual(a[0]["event"], "Winter Storm Warning")
        self.assertEqual(local.parse_alerts({}), [])

    def test_upcoming(self):
        now = datetime(2026, 11, 17, 20, 10, tzinfo=local.TZ)     # Tuesday 8:10 PM: the Region 1 net is on
        got = local.upcoming(EVENTS, now, days=8)
        names = [(g["name"], g["start"][:16]) for g in got]
        self.assertEqual(names[0], ("Region 1 net", "2026-11-17T20:00"))
        self.assertTrue(got[0]["live"])
        self.assertIn(("Region 1 net", "2026-11-24T20:00"), names)
        self.assertNotIn("Red Cross HF", [g["name"] for g in got])        # first occurrence is Dec 2
        self.assertNotIn("GBARC meeting", [g["name"] for g in got])       # 2nd Thursday was Nov 12, next is Dec 10
        dec = local.upcoming(EVENTS, datetime(2026, 12, 1, 9, 0, tzinfo=local.TZ), days=10)
        self.assertIn(("Red Cross HF", "2026-12-02T20:00"), [(g["name"], g["start"][:16]) for g in dec])
        self.assertIn(("GBARC meeting", "2026-12-10T19:00"), [(g["name"], g["start"][:16]) for g in dec])

    def test_last_weekday_rule(self):
        first = datetime(2026, 1, 1, tzinfo=local.TZ)
        self.assertTrue(local._occurs("FREQ=MONTHLY;BYDAY=-1MO", first, datetime(2026, 11, 30).date()))
        self.assertFalse(local._occurs("FREQ=MONTHLY;BYDAY=-1MO", first, datetime(2026, 11, 23).date()))


class Repeaters(unittest.TestCase):
    REPS = [{"call": "KB1AAA"}, {"call": "W1AAA"}, {"call": "N1ZU"}, {"call": "KC1NEX-B"}, {"call": "W1EE"}]

    def test_states(self):
        now = 1_800_000_000
        posts = [   # newest first, like recent_posts()
            {"title": "Reg 1 net tonight on N1ZU", "snippet": "", "url": "u4", "source": "R1", "published": now - 3600},
            {"title": "Weekly net", "snippet": "on W1AAA, also linked to KB1AAA", "url": "u3", "source": "G", "published": now - 7200},
            {"title": "KB1AAA NETWORK DOWN STATEWIDE", "snippet": "The KB1AAA is down and all repeaters are unlinked The W1AAA is in full working use for our local area",
             "url": "u2", "source": "R1", "published": now - 3 * 86400},
            {"title": "KC1NEX D-STAR off the air", "snippet": "", "url": "u1", "source": "G", "published": now - 20 * 86400},
        ]
        st = {r["call"]: r for r in local.repeater_status(self.REPS, posts, now)}
        self.assertEqual(st["KB1AAA"]["state"], "down")                  # a later mention does not clear an outage report
        self.assertEqual(st["KB1AAA"]["latest"]["url"], "u3")
        self.assertEqual(st["W1AAA"]["state"], "up")                     # named in the outage post only as working
        self.assertEqual(st["N1ZU"]["state"], "mention")
        self.assertEqual(st["KC1NEX-B"]["state"], "mention")            # the outage report is older than the hold window
        self.assertEqual(st["W1EE"]["state"], "quiet")
        self.assertEqual([r["call"] for r in local.repeater_status(self.REPS, posts, now)][0], "KB1AAA")   # down first
        back = [{"title": "KB1AAA is back up", "snippet": "", "url": "u5", "source": "A", "published": now - 60}] + posts
        self.assertEqual({r["call"]: r for r in local.repeater_status(self.REPS, back, now)}["KB1AAA"]["state"], "up")


class Skip(unittest.TestCase):
    def test_store_skip(self):
        import sqlite3
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE items(url TEXT UNIQUE, title, source, kind, published, fetched, snippet)")
        now = 1794900000
        ents = [("Re: Ham2K", "https://g/1", "", ""), ("GOES Northeast briefing, Mon", "https://g/2", "", ""), ("Field Day plans", "https://g/3", "", "")]
        ents = [e + (now - 60,) for e in ents]
        n = collector.store(con, "SARC", "community", ents, now, skip=r"^Re:|GOES Northeast briefing")
        self.assertEqual(n, 1)
        self.assertEqual([r[0] for r in con.execute("SELECT title FROM items")], ["Field Day plans"])


if __name__ == "__main__":
    unittest.main()
