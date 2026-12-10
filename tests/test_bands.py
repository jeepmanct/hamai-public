"""bands.py parsing, offline: HamQSL XML and NOAA Kp rows in, Bands-tab data out."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bands

XML = """<?xml version="1.0" encoding="UTF-8" ?>
<solar><solardata>
 <updated> 16 Nov 2026 1548 GMT</updated><solarflux>122</solarflux><aindex> 4</aindex><kindex> 1</kindex><xray>B6.5</xray>
 <sunspots>95</sunspots><muf>NoRpt</muf><geomagfield>VR QUIET</geomagfield>
 <calculatedconditions><band name="80m-40m" time="day">Fair</band><band name="80m-40m" time="night">Good</band>
  <band name="12m-10m" time="day">Fair</band><band name="12m-10m" time="night">Poor</band></calculatedconditions>
 <calculatedvhfconditions><phenomenon name="E-Skip" location="north_america">Band Closed</phenomenon></calculatedvhfconditions>
</solardata></solar>"""


class Parse(unittest.TestCase):
    def test_hamqsl(self):
        d = bands.parse_hamqsl(XML)
        self.assertEqual(d["updated"], "16 Nov 2026 1548 GMT")
        nums = dict(d["numbers"])
        self.assertEqual(nums["Solar flux (SFI)"], "122")
        self.assertEqual(nums["Geomagnetic field"], "VR QUIET")
        self.assertNotIn("MUF", nums)                        # "NoRpt" is left out
        self.assertEqual(d["hf"], [{"band": "80m-40m", "day": "Fair", "night": "Good"}, {"band": "12m-10m", "day": "Fair", "night": "Poor"}])
        self.assertEqual(d["vhf"], [{"name": "E-Skip", "where": "north america", "state": "Band Closed"}])

    def test_kp_both_shapes_and_header(self):
        rows = [["time_tag", "Kp"], ["2026-11-16 09:00:00.000", "0.67"], ["2026-11-16 12:00:00.000", "1.33"]]
        self.assertEqual(bands.parse_kp(rows), [["2026-11-16T09:00", 0.67], ["2026-11-16T12:00", 1.33]])
        self.assertEqual(bands.parse_kp([{"time_tag": "2026-11-16T15:00:00", "Kp": 2.0}]), [["2026-11-16T15:00", 2.0]])
        self.assertEqual(len(bands.parse_kp([["2026-11-01 00:00", 1]] * 40)), 24)   # last 3 days of 3-hour values

    def test_scales_and_forecast_max(self):
        d = bands.parse_scales({"0": {"R": {"Scale": "0"}, "S": {"Scale": None}, "G": {"Scale": "2"}},
                                "1": {"DateStamp": "2026-12-04", "R": {"MinorProb": "25", "MajorProb": "5"}, "S": {"Prob": "1"}, "G": {"Scale": "1"}}})
        self.assertEqual(d["now"], {"R": "0", "S": "0", "G": "2"})
        self.assertEqual(d["days"], [{"date": "2026-12-04", "g": "1", "r_minor": "25", "r_major": "5", "s": "1"}])
        rows = [{"time_tag": "2026-12-04T00:00:00", "kp": 7, "observed": "observed"}, {"time_tag": "2026-12-04T15:00:00", "kp": 3.67, "observed": "predicted"},
                {"time_tag": "2026-12-04T18:00:00", "kp": 2, "observed": "predicted"}, {"time_tag": "bad"}]
        self.assertEqual(bands.parse_kp_max(rows), {"2026-12-04": 3.67})

    def test_get_survives_failures(self):
        with mock.patch.object(bands.requests, "get", side_effect=OSError("down")):
            d = bands.get()
        self.assertEqual(d["hf"], [])
        self.assertEqual(len(d["errors"]), 3)
        self.assertEqual(d["scales"], {})


if __name__ == "__main__":
    unittest.main()
