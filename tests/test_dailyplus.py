"""dailyplus.py layout and boxes, offline."""
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dailyplus
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ct_station


def item(i, title="Story", source=None, category="other", muted=False, local=False):
    return {"id": i, "title": f"{title} {i}", "tags": [], "source": source or f"S{i}", "category": category, "muted": muted, "local": local}


class Layout(unittest.TestCase):
    def setUp(self):
        ct_station.use(self)

    def test_sizes_no_repeats_and_source_cap(self):
        items = [item(i, source="Flood") for i in range(20)] + [item(i) for i in range(20, 120)]
        top, sections, more = dailyplus.layout(items, 25, 25)
        ids = [x["id"] for x in top + more]
        self.assertEqual((len(top), sections, len(more)), (25, [], 25))
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(sum(x["source"] == "Flood" for x in top), 2)

    def test_sections_get_stories_that_missed_the_top(self):
        items = [item(i) for i in range(60)] + [item(100, "VK9 DXpedition"), item(101, "POTA weekend"),
                                                  item(102, "Net notes", muted=True, local=True), item(103, "Muted noise", muted=True)]
        top, sections, more = dailyplus.layout(items, 25, 25)
        got = {h: [x["id"] for x in s] for h, s in sections}
        self.assertEqual(got, {"DX and DXpeditions": [100], "Parks and summits": [101], dailyplus.LOCAL_HEADING: [102]})
        self.assertEqual(len(top) + 3, 25)
        self.assertNotIn(103, [x["id"] for x in top + more])


class Today(unittest.TestCase):
    def test_parts_and_missing_parts(self):
        ct_station.use(self)
        now = datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc)
        self.assertEqual(dailyplus.on_air({}, {}, {}, now), {})
        self.assertEqual(dailyplus.render_on_air({}), ("", ""))
        d = dailyplus.on_air(
            {}, {"contests": [{"name": "A <test>", "when": "w", "start": "2026-12-04T22:00Z", "end": "2026-12-06T16:00Z"},
                              {"name": "Later", "when": "w", "start": "2026-12-20T00:00Z", "end": "2026-12-21T00:00Z"}],
                 "dxpeditions": [{"call": "VK9XY", "where": "Christmas I", "end": "2026-12-04", "live": True}]},
            {"nets": [{"name": "Friday net", "start": "2026-12-04T20:00:00-05:00"}, {"name": "Sunday net", "start": "2026-12-06T20:00:00-05:00"}]}, now)
        self.assertEqual(d["contests"], [("A <test>", "w", False)])
        self.assertEqual(d["nets"], [("8:00 PM", "Friday net")])
        self.assertEqual(d["dx"], [("VK9XY", "Christmas I", "Dec 4")])
        txt, htm = dailyplus.render_on_air(d)
        self.assertIn("\n  VK9XY - Christmas I (to Dec 4)\n", txt)
        self.assertIn("A &lt;test&gt;", htm)
        self.assertNotIn("Band conditions", htm)

if __name__ == "__main__":
    unittest.main()
