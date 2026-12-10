"""licensees.py offline: a fake FCC daily zip -> new / upgrade / vanity events in our ZIPs, renewals and other areas ignored."""
import io
import os
import sqlite3
import sys
import unittest
import zipfile
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import licensees
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ct_station

TODAY = datetime(2026, 11, 17)


def lic(sid, call, cls, prev_cls="", prev_call="", city="ANYTOWN", st="CT", zp="066141234", hist=()):
    hd = f"HD|{sid}|||{call}|A|HA|11/10/2026|11/10/2036"
    en = f"EN|{sid}|||{call}|L||DOE, JANE|JANE||DOE|||||1 MAIN ST|{city}|{st}|{zp}|"
    am = f"AM|{sid}|||{call}|{cls}|D|1||||||||{prev_call}|{prev_cls}|"
    hs = [f"HS|{sid}||{call}|{d}|{c}" for d, c in hist]
    return hd, en, am, hs


def blob(lics):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for i, name in enumerate(("HD.dat", "EN.dat", "AM.dat")):
            z.writestr(name, "\n".join(x[i] for x in lics))
        z.writestr("HS.dat", "\n".join(h for x in lics for h in x[3]))
    return b.getvalue()


LICS = [lic(1, "KC1NEW", "T", hist=[("11/12/2026", "SYSGRT"), ("11/12/2026", "LIISS")]),
        lic(2, "W1UP", "E", prev_cls="G", city="NORWALK", zp="06851", hist=[("03/01/2015", "LIISS"), ("11/14/2026", "LIMOD")]),
        lic(3, "N1VAN", "E", prev_call="KC1OLD", hist=[("11/10/2026", "LIISS"), ("11/10/2026", "VANGRT")]),
        lic(4, "K1REN", "G", hist=[("05/01/2016", "LIISS"), ("11/13/2026", "LIREN")]),            # renewal: not news
        lic(5, "KC1FAR", "T", city="HARTFORD", zp="06103", hist=[("11/12/2026", "LIISS")]),      # outside the area
        lic(6, "AA1OLD", "T", hist=[("09/01/2026", "LIISS")])]                                  # issued too long ago


class Licensees(unittest.TestCase):
    def setUp(self):
        ct_station.use(self)

    def test_events(self):
        ev = {e["call"]: e for e in licensees.events(licensees.parse(blob(LICS)), TODAY, set(licensees.ZIPS))}
        self.assertEqual(sorted(ev), ["KC1NEW", "N1VAN", "W1UP"])
        self.assertEqual((ev["KC1NEW"]["kind"], ev["KC1NEW"]["day"], ev["KC1NEW"]["zip"], ev["KC1NEW"]["name"]), ("new", "2026-11-12", "06614", "Jane Doe"))
        self.assertEqual((ev["W1UP"]["kind"], ev["W1UP"]["prev_cls"]), ("upgrade", "G"))
        self.assertEqual((ev["N1VAN"]["kind"], ev["N1VAN"]["prev_call"]), ("vanity", "KC1OLD"))
        self.assertNotIn("street", " ".join(map(str, ev["KC1NEW"].values())).lower())

    def test_update_listing_and_push(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        b = blob(LICS)
        found, stored, errors = licensees.update(con, TODAY, getter=lambda d: b)
        self.assertEqual((stored, errors), (3, []))                   # the same files every day: stored once
        self.assertEqual(licensees.update(con, TODAY, getter=lambda d: b)[1], 0)
        with mock.patch.object(licensees, "datetime", wraps=datetime) as dtm:
            dtm.now.return_value = TODAY
            L = licensees.listing(con)
        self.assertEqual(L["counts"], {"new": 1, "upgrade": 1, "vanity": 1})
        self.assertTrue(next(r for r in L["rows"] if r["call"] == "KC1NEW")["home"])
        with mock.patch("watch.notify") as n:
            msg = licensees.weekly_push(con, {}, TODAY)
        self.assertIn("1 new: KC1NEW (Anytown)", msg)
        self.assertIn("W1UP to Amateur Extra", msg)
        self.assertEqual(n.call_args.kwargs["kind"], "report")

    def test_bad_day_is_reported(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        _, _, errors = licensees.update(con, TODAY, getter=lambda d: (_ for _ in ()).throw(OSError("down")))
        self.assertEqual(len(errors), 7)


if __name__ == "__main__":
    unittest.main()
