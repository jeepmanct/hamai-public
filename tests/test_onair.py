"""spots.py and onair.py parsing, offline: POTA / DX Summit JSON and the WA7BNM / NG3K RSS in, tab data out."""
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import onair
import spots
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ct_station

NOW = datetime(2026, 11, 16, 18, 45, tzinfo=timezone.utc)
CONTESTS = """<?xml version="1.0" encoding="utf-8" ?><rss version="2.0"><channel>
<item><title>Long One</title><link>https://c/1</link><description>0000Z, Nov 14 to 2359Z, Nov 16</description></item>
<item><title>Split</title><link>https://c/2</link><description>1900Z-2300Z, Nov 14 (CW/Digital) and 0100Z-0500Z, Nov 17 (Phone)</description></item>
<item><title>Over</title><link>https://c/3</link><description>1300Z-1400Z, Nov 16</description></item>
<item><title>Midnight</title><link>https://c/4</link><description>2300Z-0100Z, Nov 16</description></item>
<item><title>Junk</title><link>https://c/5</link><description>see website</description></item>
</channel></rss>"""
ADXO = """<?xml version="1.0" ?><rss version="2.0"><channel>
<item><title>Tanzania: Oct 19-Nov 19, 2026 -- 5H3MB -- QSL via: IK2GZU</title><link>https://q/5H3MB</link>
<description>
Oct 19-Nov 19, 2026 --
Source: OPDX (Sep 23, 2026) --
By IK2GZU fm Ilembula; 80-10m; CW
</description></item>
<item><title>Falkland Is: Dec 12, 2026-Jan 2, 2027 -- VP8THW -- QSL via: LoTW</title><link>https://q/VP8THW</link><description></description></item>
<item><title>Montserrat: Nov 3-15, 2026 -- VP2MCV -- QSL via: LoTW</title><link>https://q/old</link><description></description></item>
<item><title>Peter I: Feb 1-28, 2027 -- 3Y0L -- QSL via: LoTW</title><link>https://q/far</link><description></description></item>
<item><title>Nothing useful</title><link>x</link><description></description></item>
</channel></rss>"""


class Contests(unittest.TestCase):
    def test_parse(self):
        cs = onair.parse_contests(CONTESTS, NOW)
        self.assertEqual([c["name"] for c in cs], ["Long One", "Midnight", "Split"])       # live first, then by start; past ones and junk dropped
        self.assertTrue(cs[0]["live"])
        self.assertEqual((cs[1]["start"], cs[1]["end"]), ("2026-11-16T23:00Z", "2026-11-17T01:00Z"))   # past midnight
        self.assertEqual((cs[2]["start"], cs[2]["note"], cs[2]["live"]), ("2026-11-17T01:00Z", "Phone", False))   # the next segment

    def test_year_wraps(self):
        dec = datetime(2026, 12, 30, tzinfo=timezone.utc)
        self.assertEqual(onair.parse_contest_times("0000Z-0100Z, Jan 2", dec)[0][0].year, 2027)
        self.assertEqual(onair.parse_contest_times("0000Z-0100Z, Dec 28", datetime(2027, 1, 2, tzinfo=timezone.utc))[0][0].year, 2026)


class DXpeditions(unittest.TestCase):
    def test_title(self):
        d = onair.parse_dx_title("Falkland Is: Dec 12, 2026-Jan 2, 2027 -- VP8THW -- QSL via: LoTW")
        self.assertEqual((d["where"], d["call"], d["start"], d["end"], d["qsl"]), ("Falkland Is", "VP8THW", "2026-12-12", "2027-01-02", "LoTW"))
        self.assertEqual(onair.parse_dx_title("Montserrat: Nov 3-16, 2026 -- VP2MCV -- QSL via: LoTW")["end"], "2026-11-16")
        self.assertIsNone(onair.parse_dx_title("Nothing useful"))

    def test_window(self):
        ds = onair.parse_dxpeditions(ADXO, NOW)
        self.assertEqual([d["call"] for d in ds], ["5H3MB", "VP8THW"])        # ended and >60 days away are dropped
        self.assertTrue(ds[0]["live"])
        self.assertEqual(ds[0]["info"], "By IK2GZU fm Ilembula; 80-10m; CW")

    def test_get_survives_failures(self):
        with mock.patch.object(onair.requests, "get", side_effect=OSError("down")):
            d = onair.get(NOW)
        self.assertEqual((d["contests"], d["dxpeditions"], len(d["errors"])), ([], [], 4))
        self.assertEqual(d["hamfests"], [])


FESTS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Ham Radio University April 17, 2027 LIU Post College in Brookville, New York</title><link>https://q/hru</link></item>
<item><title>Texoma Hamarama 2026 - 24 October - Ardmore, OK</title><link>https://q/old</link></item>
<item><title>Winter Tailgate Dec. 5th 2026 - Danbury, CT</title><link>https://q/ct</link></item>
<item><title>Swap meet sometime soon</title><link>https://q/nodate</link></item>
</channel></rss>"""
CONV = """<p>April 17 | <a href="https://www.arrl.org/hamfests/hru">Ham Radio University</a>, ARRL Hudson Division Convention, Brookville, New York</p>
<p>August 14 | <a href="/hamfests/cin">Cincinnati Hamfes</a>t, ARRL Great Lakes Division Convention, Owensville, Ohio</p>"""


class HamfestsAndHistory(unittest.TestCase):
    def setUp(self):
        ct_station.use(self)

    def test_hamfests(self):
        r = onair.parse_hamfests(FESTS, NOW)
        self.assertEqual([e["start"] for e in r], ["2026-12-05", "2027-04-17"])      # past and undated threads are dropped
        self.assertEqual([e["near"] for e in r], [True, True])                          # CT by state code, New York by name
        self.assertEqual(r[0]["state"], "CT")

    def test_conventions_and_merge(self):
        c = onair.parse_conventions(CONV, NOW)
        self.assertEqual((c[0]["start"], c[1]["start"]), ("2027-04-17", "2027-08-14"))
        self.assertEqual(c[1]["title"], "Cincinnati Hamfest, ARRL Great Lakes Division Convention, Owensville, Ohio")
        self.assertEqual(c[1]["url"], "https://www.arrl.org/hamfests/cin")

    def test_history(self):
        h = onair.history(datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc))
        self.assertEqual(sorted(e["year"] for e in h["today"]), [1901, 1961])
        h = onair.history(datetime(2026, 11, 16, 9, 0, tzinfo=timezone.utc))
        self.assertEqual([e["year"] for e in h["today"]], [1974])
        self.assertEqual(h["next"][0]["in_days"], 12)                                  # Nov 28


class Spots(unittest.TestCase):
    def test_band(self):
        self.assertEqual([spots.band(f) for f in (14074, "7037.3", 50313, 1000, None, "x")], ["20m", "40m", "6m", "", "", ""])

    def test_pota(self):
        rows = [{"activator": "NZ1I", "frequency": "21074", "mode": "ft8", "reference": "US-7719", "name": "Misquamicut State Beach",
                 "locationDesc": "US-RI", "grid6": "FN41ch", "spotTime": "2026-11-16T18:43:42", "spotter": "NZ1I", "comments": "qsy"},
                {"activator": "BAD", "invalid": True}, "junk"]
        s = spots.parse_pota(rows)
        self.assertEqual(len(s), 1)
        self.assertEqual((s[0]["call"], s[0]["band"], s[0]["mode"], s[0]["time"]), ("NZ1I", "15m", "FT8", "2026-11-16T18:43"))

    def test_dxsummit(self):
        s = spots.parse_dxsummit([{"dx_call": "C8K", "frequency": 7037.3, "dx_country": "Mozambique", "time": "2026-11-16T18:43:31",
                                   "de_call": "KL5E-@", "info": "up"}, {"dx_call": "X", "frequency": None, "time": "2026-11-16T18:44:00"}])
        self.assertEqual([x["call"] for x in s], ["X", "C8K"])          # newest first
        self.assertEqual((s[1]["band"], s[1]["spotter"]), ("40m", "KL5E"))
        self.assertEqual(s[0]["band"], "")


if __name__ == "__main__":
    unittest.main()
