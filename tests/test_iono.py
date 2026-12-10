"""iono.py offline: NVIS/DX band rules, the plain-English summary, picking a fresh station, and net-time NVIS warnings."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from zoneinfo import ZoneInfo
import iono

NOW = datetime(2026, 11, 17, 20, 0, tzinfo=ZoneInfo("America/New_York")).timestamp()


def st(code, t, fof2=8.6, mufd=30.0):
    return {"station": {"code": code, "name": code + " name", "latitude": "42.6", "longitude": "-71.5"}, "time": t, "fof2": fof2, "mufd": mufd, "hmf2": 232, "cs": 75}


class Iono(unittest.TestCase):
    def test_nvis_and_dx(self):
        nv = {x["band"]: x["state"] for x in iono.nvis(8.65)}
        self.assertEqual((nv["80m"], nv["40m"], nv["30m"]), ("good", "good", "skips"))
        self.assertEqual({x["band"]: x["state"] for x in iono.nvis(7.5)}["40m"], "marginal")
        self.assertEqual([x["band"] for x in iono.dx(22.0) if x["open"]][-1], "15m")
        self.assertEqual(iono.summary({"fof2": 8.65, "mufd": 30.0}), "NVIS: 80m, 60m and 40m good. Long hops open up to 10m (MUF 30.0 MHz).")
        self.assertEqual(iono.summary({"fof2": 4.2, "mufd": 14.3}), "NVIS: no band solid, 80m marginal. Long hops open up to 20m (MUF 14.3 MHz).")

    def test_pick_prefers_fresh(self):
        fresh, stale = "2026-11-18T00:50:00", "2024-08-22T19:07:30"   # NOW is 01:00 UTC on the 18th
        r, backup = iono.pick([st("MHJ45", fresh), st("AL945", fresh)], "MHJ45", NOW)
        self.assertEqual((r["code"], backup, r["age_min"]), ("MHJ45", False, 10))
        r, backup = iono.pick([st("MHJ45", stale), st("AL945", fresh)], "MHJ45", NOW)
        self.assertEqual((r["code"], backup), ("AL945", True))
        r, backup = iono.pick([st("MHJ45", stale)], "MHJ45", NOW)          # nothing fresh: show the stale one, flagged by its age
        self.assertEqual(r["code"], "MHJ45")

    def test_advice(self):
        self.assertIsNone(iono.advice(8.65, 7.28))
        self.assertIn("marginal", iono.advice(4.2, 3.915))
        self.assertIn("80m should work", iono.advice(6.0, 7.28))

    def test_hf_nets_reads_frequency(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "local_nets.json").write_text(json.dumps({"events": [
            {"name": "Red Cross HF", "start": "20261202T200000", "mins": 60, "rrule": "FREQ=MONTHLY;BYDAY=1WE", "where": "3.915 MHz", "desc": ""},
            {"name": "Region 1 net", "start": "20261110T200000", "mins": 30, "rrule": "FREQ=WEEKLY;BYDAY=TU", "where": "N1LLL 146.775 MHz", "desc": ""}]}))
        with mock.patch.object(iono.db, "ROOT", tmp):
            nets = iono.hf_nets(datetime(2026, 12, 2, 19, 15, tzinfo=iono.TZ))
        self.assertEqual([(n["name"], n["mhz"]) for n in nets], [("Red Cross HF", 3.915)])   # the 2m net is not HF


class AskBlock(unittest.TestCase):
    def test_live_block_includes_ionosonde(self):
        import app
        fake = {"station": {"name": "Millstone Hill", "code": "MHJ45", "age_min": 5, "fof2": 8.6, "mufd": 30.0, "hmf2": 232}, "summary": "NVIS: 80m good."}
        with mock.patch.object(app, "cached", side_effect=lambda k, ttl, fn: fake if k == "iono" else {"updated": "", "numbers": [], "hf": [], "vhf": [], "kp": []}):
            out = app._ask_live("Will 40m NVIS work for the net tonight?")
        self.assertIn("foF2 8.6 MHz", out)


if __name__ == "__main__":
    unittest.main()
