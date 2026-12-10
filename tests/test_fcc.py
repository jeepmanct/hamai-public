"""fcc.py offline: docket number parsing, deadlines from Federal Register documents, and the per-docket summary."""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fcc


class Fcc(unittest.TestCase):
    def test_norm_docket(self):
        self.assertEqual(fcc.norm_docket("WT Docket No. 16-239"), ["16-239"])
        self.assertEqual(fcc.norm_docket("IB Docket Nos. 18-313, 22-271"), ["18-313", "22-271"])
        self.assertEqual(fcc.norm_docket("RM-11785"), ["RM-11785"])
        self.assertEqual(fcc.norm_docket("FCC 26-64"), [])            # an FCC document number, not a docket
        self.assertEqual(fcc.norm_docket("FR ID 374712"), [])

    def test_deadlines(self):
        doc = {"comments_close_on": "2026-12-07", "dates": "Comments are due on or before December 7, 2026; reply comments are due on or before January 6, 2027."}
        self.assertEqual(fcc.deadlines(doc), ("2026-12-07", "2027-01-06"))
        self.assertEqual(fcc.deadlines({}), (None, None))

    def test_summarize(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        fcc.ensure(con)
        con.execute("INSERT INTO fcc_dockets(name,title,why,first_seen) VALUES('26-169','D2D','ARRL filed here',0)")
        con.execute("INSERT INTO fcc_events VALUES('26-169','2026-11-01','fr','Proposed Rule: D2D','Federal Register','u1',?)",
                    ('{"comments": "2026-12-07", "replies": "2027-01-06"}',))
        con.execute("INSERT INTO fcc_events VALUES('26-169','2026-11-10','filing','Comment','ARRL, The National Association for Amateur Radio','u2',NULL)")
        fcc.summarize(con, today="2026-11-17")
        d = con.execute("SELECT * FROM fcc_dockets").fetchone()
        self.assertEqual((d["next_deadline"], d["deadline_kind"], d["last_activity"], d["arrl_last"]), ("2026-12-07", "Comments due", "2026-11-10", "2026-11-10"))
        fcc.summarize(con, today="2026-12-20")                         # comments closed: the reply deadline is next
        self.assertEqual(con.execute("SELECT next_deadline, deadline_kind FROM fcc_dockets").fetchone()[:], ("2027-01-06", "Reply comments due"))


if __name__ == "__main__":
    unittest.main()
