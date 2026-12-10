"""dxpath.py, software.py and onair weekend offline: call-sign lookup, great-circle maths, path MUF, daylight, release parsing,
'I run this' pushes, and which contests count as this weekend."""
import json
import os
import sqlite3
import sys
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dxpath
import onair
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ct_station
import software

CTY = """Norfolk Island:           32:  60:  OC:  -29.03:  -167.93:   -11.5:  VK9N:
    VK9N,=VK9NA;
Australia:                30:  59:  OC:  -23.70:  -132.33:   -10.0:  VK:
    AX,VK,VK6(29)[58]<-32.0/-116.0>;
Barbados:                 08:  11:  NA:   13.18:    59.55:     4.0:  8P:
    8P;
Tanzania:                 37:  53:  AF:   -5.75:   -33.92:    -3.0:  5H:
    5H,5I;
United States:            05:  08:  NA:   37.53:    91.67:     5.0:  K:
    AA,K,N,W;
"""
NOON_UTC = datetime(2026, 11, 17, 17, 0, tzinfo=timezone.utc).timestamp()     # midday in Connecticut
NIGHT_UTC = datetime(2026, 11, 18, 6, 0, tzinfo=timezone.utc).timestamp()     # 1 am in Connecticut, night over the Atlantic


def sonde(code, lat, lon, mufd=25.0, fof2=7.0):
    return {"code": code, "name": code, "lat": lat, "lon": lon, "mufd": mufd, "fof2": fof2}


class Locate(unittest.TestCase):
    def setUp(self):
        self.cty = dxpath.load_cty(CTY)

    def test_exact_prefix_and_portable(self):
        self.assertEqual(dxpath.locate("VK9NA", self.cty)["name"], "Norfolk Island")     # =VK9NA exact
        self.assertEqual(dxpath.locate("VK9NX", self.cty)["name"], "Norfolk Island")     # VK9N prefix beats VK
        self.assertEqual(dxpath.locate("VK2ABC", self.cty)["name"], "Australia")
        self.assertEqual(dxpath.locate("8P/W1XYZ", self.cty)["name"], "Barbados")         # the short part is the prefix
        self.assertEqual(dxpath.locate("W1XYZ/P", self.cty)["name"], "United States")     # /P ignored
        self.assertIsNone(dxpath.locate("QQ1XX", self.cty))

    def test_longitudes_are_east_positive(self):
        self.assertAlmostEqual(dxpath.locate("8P9X", self.cty)["lon"], -59.55)
        self.assertAlmostEqual(dxpath.locate("VK6AA", self.cty)["lon"], 116.0)         # <lat/lon> override on VK6


class Geometry(unittest.TestCase):
    def test_great_circle(self):
        km, brg = dxpath.gc(dxpath.HOME, (13.18, -59.55))         # Anytown to Barbados
        self.assertTrue(3300 < km < 3450, km)
        self.assertTrue(145 < brg < 160, brg)
        pts, hop = dxpath.control_points(dxpath.HOME, (-29.03, 167.93))
        self.assertEqual(len(pts), 4)
        self.assertTrue(3500 < hop <= 4000)

    def test_sun(self):
        self.assertTrue(dxpath.sun_up(41.2, -73.1, NOON_UTC))
        self.assertFalse(dxpath.sun_up(41.2, -73.1, NIGHT_UTC))

    def test_their_bands(self):
        self.assertEqual(dxpath.their_bands("By IK2GZU; 80-10m; CW"), {"80m", "40m", "30m", "20m", "17m", "15m", "12m", "10m"})
        self.assertEqual(dxpath.their_bands("40-6m; SSB CW FT8"), {"40m", "30m", "20m", "17m", "15m", "12m", "10m", "6m"})
        self.assertIsNone(dxpath.their_bands("holiday style; QSL via LoTW"))


class Path(unittest.TestCase):
    ent = {"name": "Barbados", "lat": 13.18, "lon": -59.55}

    def test_one_hop_measured(self):
        p = dxpath.path(dxpath.HOME, self.ent, [sonde("PR", 18.5, -67.1, mufd=22.0)], "40-10m", NIGHT_UTC)
        self.assertEqual(p["coverage"], "full")
        self.assertEqual(p["best"], "15m")
        self.assertEqual([b["band"] for b in p["bands"]][0], "40m")              # only the bands they said they use

    def test_low_bands_shut_in_daylight(self):
        p = dxpath.path(dxpath.HOME, self.ent, [sonde("PR", 18.5, -67.1, mufd=22.0)], "", NOON_UTC)
        b = {x["band"]: x for x in p["bands"]}
        self.assertFalse(b["80m"]["open"])
        self.assertEqual(b["80m"]["why"], "daylight on the path")
        self.assertTrue(b["40m"]["open"])
        p = dxpath.path(dxpath.HOME, self.ent, [sonde("PR", 18.5, -67.1, mufd=22.0)], "", NIGHT_UTC)
        self.assertTrue({x["band"]: x for x in p["bands"]}["80m"]["open"])

    def test_no_estimate_without_coverage(self):
        far = {"name": "Norfolk Island", "lat": -29.03, "lon": 167.93}
        p = dxpath.path(dxpath.HOME, far, [sonde("MHJ", 42.6, -71.5)], "", NIGHT_UTC)   # 1 of 4 hops measured
        self.assertEqual((p["coverage"], p["muf"], p["best"]), ("none", None, None))
        self.assertTrue(all(b["open"] is None for b in p["bands"]))
        self.assertEqual(p["ionosondes"], [])

    def test_get_keys_by_call_and_start(self):
        dx = [{"call": "8P9X", "start": "2026-11-10", "live": True, "info": ""}, {"call": "8P9X", "start": "2027-01-10", "live": False, "info": ""}]
        st = [{"station": {"code": "PR", "name": "PR", "latitude": "18.5", "longitude": "-67.1"}, "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()), "fof2": 7.0, "mufd": 22.0}]
        with mock.patch.object(dxpath, "load_cty", return_value=dxpath.load_cty(CTY)), mock.patch("iono.fetch", return_value=st):
            got = dxpath.get(dx)["paths"]
        self.assertEqual(set(got), {"8P9X|2026-11-10", "8P9X|2027-01-10"})
        self.assertIsNotNone(got["8P9X|2026-11-10"]["muf"])
        self.assertIsNone(got["8P9X|2027-01-10"]["muf"])          # not on the air yet: no "open now"


class Software(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(software.program("Hamlib releases"), "Hamlib")
        self.assertEqual(software.version("Cloudlog 2.9.0", "Cloudlog"), "2.9.0")
        self.assertEqual(software.version("v0.25.44 — Alathfar"), "0.25.44")
        for t in ("3.2.0rc9", "Griduino v1.16 alpha", "nightly", "0.3.0-dmg-test4", "WSJT-X 3.0.0-rc2"):
            self.assertTrue(software.PRE.search(t), t)
        for t in ("2.9.0", "Hamlib 4.6.2", "SDR++ 1.2.1", "Developer notes for 2.0"):
            self.assertFalse(software.PRE.search(t), t)
        self.assertEqual(software.notes("<p>Fixes &amp; more</p>"), "Fixes & more")
        self.assertTrue(software.notes("word " * 100, 40).endswith("…"))

    def _db(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.executescript("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT); CREATE TABLE items(source TEXT, title TEXT, url TEXT, published INT, fetched INT, snippet TEXT, summary TEXT, importance INT);")
        now = int(time.time())
        rows = [("Hamlib releases", "Hamlib 4.7", "https://github.com/Hamlib/Hamlib/releases/tag/4.7", now - 3600, now - 60, "Notes", ""),
                ("Hamlib releases", "Hamlib 4.8rc1", "https://github.com/Hamlib/Hamlib/releases/tag/4.8rc1", now - 1800, now - 60, "", ""),
                ("Pat releases", "v1.0", "https://github.com/la5nta/pat/releases/tag/v1.0", now - 3600, now - 60, "", "")]
        con.executemany("INSERT INTO items VALUES(?,?,?,?,?,?,?,0)", rows)
        con.execute("INSERT INTO meta VALUES('software_seen', ?)", (str(now - 600),))
        return con

    FEEDS = [{"name": "Hamlib releases", "url": "https://github.com/Hamlib/Hamlib/releases.atom", "kind": "code"},
             {"name": "Pat releases", "url": "https://github.com/la5nta/pat/releases.atom", "kind": "code"}]

    def test_catalog_and_pushes(self):
        con = self._db()
        with mock.patch.object(software, "code_feeds", return_value=self.FEEDS):
            c = {p["program"]: p for p in software.catalog(con)}
            self.assertEqual(c["Hamlib"]["latest"]["version"], "4.8rc1")
            self.assertTrue(c["Hamlib"]["latest"]["pre"])
            self.assertEqual(c["Hamlib"]["stable"]["version"], "4.7")
            self.assertEqual(c["Hamlib"]["repo"], "https://github.com/Hamlib/Hamlib")
            self.assertNotIn("mine", software.api(con)["programs"][0])          # the share version carries no marks
            with self.assertRaises(ValueError):
                software.set_mine(con, "Not a feed", True)
            software.set_mine(con, "Hamlib releases", True)
            with mock.patch("watch.notify") as n:
                sent = software.alerts(con, {})
            self.assertEqual(sent, ["Hamlib 4.7 is out"])                       # the rc is never pushed, Pat is not yours
            self.assertEqual(n.call_args.kwargs["kind"], "software")
            with mock.patch("watch.notify") as n:
                self.assertEqual(software.alerts(con, {}), [])                  # already seen
            self.assertEqual({p["program"]: p["mine"] for p in software.api(con, owner=True)["programs"]}, {"Hamlib": True, "Pat": False})


class Weekend(unittest.TestCase):
    def setUp(self):
        ct_station.use(self)
        self.C = [onair.tag({"name": "ARRL Sweepstakes Contest, SSB", "start": "2026-11-21T21:00Z", "end": "2026-11-23T02:59Z", "live": False}),
         onair.tag({"name": "Connecticut QSO Party", "start": "2026-11-22T13:00Z", "end": "2026-11-22T22:00Z", "live": False}),
         onair.tag({"name": "Tuesday's Telegraphy Contest", "start": "2026-11-17T19:30Z", "end": "2026-11-17T20:30Z", "live": False}),
         onair.tag({"name": "K1USN Slow Speed Test", "start": "2026-11-20T20:00Z", "end": "2026-11-20T21:00Z", "live": False})]

    def test_tags(self):
        self.assertTrue(self.C[0]["major"])
        self.assertTrue(self.C[1]["near"])
        self.assertFalse(self.C[3]["major"])

    def test_this_weekend(self):
        for now in (datetime(2026, 11, 17, 15, 0, tzinfo=timezone.utc), datetime(2026, 11, 21, 15, 0, tzinfo=timezone.utc), datetime(2026, 11, 22, 23, 0, tzinfo=timezone.utc)):
            got, fri = onair.weekend(self.C, now)
            self.assertEqual(fri, "2026-11-20", now)
            self.assertEqual([c["name"] for c in got], ["Connecticut QSO Party", "ARRL Sweepstakes Contest, SSB", "K1USN Slow Speed Test"])


if __name__ == "__main__":
    unittest.main()
