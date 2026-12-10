"""qrzlookup.py offline: callsign checks and how a QRZ XML answer is trimmed (no street, e-mail or phone)."""
import os
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import qrzlookup

XML = """<QRZDatabase><Callsign><call>W1AW</call><fname>ARRL</fname><name>HQ Club</name><addr1>225 Main St</addr1><addr2>Newington</addr2>
<state>CT</state><country>United States</country><email>x@y.z</email><grid>FN31pr</grid><lotw>1</lotw><eqsl>0</eqsl><mqsl>1</mqsl><bio>12</bio></Callsign></QRZDatabase>"""


class T(unittest.TestCase):
    def test_callsign_check(self):
        for ok in ("W1AW", "5H3MB", "VP8/G3XYZ", "DL1ABC/P", "3Y0L"):
            self.assertTrue(qrzlookup.CALL_RE.match(ok), ok)
        for bad in ("", "hello world", "W1AW; DROP", "1234", "A" * 20):
            self.assertFalse(qrzlookup.lookup(bad)["ok"], bad)

    def test_shape_leaves_out_private_fields(self):
        r = qrzlookup.shape(ET.fromstring(XML), "W1AW")
        self.assertEqual((r["name"], r["where"], r["lotw"], r["eqsl"], r["mail"], r["bio"]), ("ARRL HQ Club", "Newington, CT, United States", True, False, True, True))
        self.assertNotIn("225 Main", str(r))
        self.assertNotIn("x@y.z", str(r))


if __name__ == "__main__":
    unittest.main()
