"""handbook.py: file-name parsing, printed page labels, query building, and an end-to-end index + search on a tiny generated PDF.
Also guards that a share-link Ask (api_ask with the default) never reads the Handbook."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import handbook

T = handbook.TOP


def tiny_pdf(pages):
    """A minimal valid PDF with one line of Helvetica text per page (enough for pdftotext)."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objs)} 0 R >>")
        kids.append(len(objs))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    out, offs = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{n} 0 obj\n{o}\nendobj\n".encode()
    x = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n".encode()
    return out


class Parse(unittest.TestCase):
    def test_describe(self):
        self.assertEqual(handbook.describe(f"{T}/Supplemental Content/Chapter 21/Projects for HF/A Wideband 80-Meter Dipole N6LF.pdf"),
                         ("A Wideband 80-Meter Dipole", "N6LF", 21, "Projects for HF"))
        self.assertEqual(handbook.describe(f"{T}/Supplemental Content/Chapter 21/Projects for VHF and UHF/Medium Gain 2 Meter Yagi - Cebik.pdf")[:2],
                         ("Medium Gain 2 Meter Yagi", "Cebik"))
        self.assertEqual(handbook.describe(f"{T}/Chapter 20.pdf"), ("Chapter 20: Transmission Lines", "", 20, "Book"))
        self.assertEqual(handbook.describe(f"{T}/Index.pdf"), ("Index", "", None, "Book"))
        self.assertTrue(handbook.SKIP_PATHS.match(f"{T}/ARRL Handbook 102 book.pdf"))
        self.assertFalse(handbook.SKIP_PATHS.match(f"{T}/Chapter 2.pdf"))

    def test_page_label(self):
        self.assertEqual(handbook.page_label("text\n\nTransmission Lines   20.15", 20, 16), "20.15")
        self.assertEqual(handbook.page_label("20.2   Chapter 20", 20, 3), "20.2")
        self.assertEqual(handbook.page_label("no footer here", 21, 5), "21.4")
        self.assertEqual(handbook.page_label("anything", None, 5), "")

    def test_query(self):
        self.assertEqual(handbook.fts_query("How do I ground my station?"), '"ground" "station"*')
        self.assertEqual(handbook.fts_query("pi network", any_word=True), '"pi" OR "network"*')
        self.assertIsNone(handbook.fts_query("how do I"))


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        d = self.tmp / T / "Supplemental Content" / "Chapter 21" / "Projects for HF"
        d.mkdir(parents=True)
        (d / "Fan Dipole Notes - Tester.pdf").write_bytes(tiny_pdf(["A fan dipole feeds several bands", "Trim each wire for low SWR"]))
        (self.tmp / T / "Chapter 20.pdf").write_bytes(tiny_pdf(["Contents", "Velocity factor of coax is about 0.66 Transmission Lines 20.1"]))
        (self.tmp / T / "ARRL Handbook 102 book.pdf").write_bytes(tiny_pdf(["velocity factor duplicate"]))
        (d / "calc.xls").write_bytes(b"not really a spreadsheet")
        self.p = [mock.patch.object(handbook, "DB", self.tmp / "hb.db"), mock.patch.object(handbook, "base_dir", lambda: self.tmp)]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        shutil.rmtree(self.tmp)

    @unittest.skipUnless(shutil.which("pdftotext"), "needs poppler")
    def test_index_search_page_file(self):
        s = handbook.index(quiet=True)
        self.assertEqual(s["docs"], 3)                       # the whole-book duplicate is skipped; the .xls is listed
        hits = handbook.search("velocity factor")
        self.assertEqual(len(hits), 1)
        self.assertEqual((hits[0]["chapter"], hits[0]["section"], hits[0]["label"]), (20, "Book", "20.1"))
        self.assertIn("ARRL Handbook, ch. 20 Transmission Lines, p. 20.1", handbook.cite(hits[0]))
        fan = handbook.search("fan dipole swr")             # all words on no single page -> falls back to any word
        self.assertEqual(fan[0]["title"], "Fan Dipole Notes")
        self.assertEqual(handbook.page(fan[0]["doc"], 2)["text"], "Trim each wire for low SWR")
        path, ctype = handbook.file_path(fan[0]["doc"])
        self.assertEqual((path.name, ctype), ("Fan Dipole Notes - Tester.pdf", "application/pdf"))
        with self.assertRaises(ValueError):
            handbook.file_path(9999)
        self.assertEqual(handbook.index(quiet=True)["unchanged"], 3)   # nothing changed: nothing re-read
        with mock.patch.object(handbook, "CACHE", self.tmp / "cache"):
            png = handbook.page_image(fan[0]["doc"], 2, 800)
            self.assertTrue(png.startswith(b"\x89PNG"))
            self.assertEqual(handbook.page_image(fan[0]["doc"], 2, 790), png)   # snapped to 800 and served from the cache
            with self.assertRaises(ValueError):
                handbook.page_image(fan[0]["doc"], 9, 800)
        ctx = handbook.context("velocity factor of coax")
        self.assertTrue(ctx and ctx[0]["cite"].startswith("ARRL Handbook, ch. 20"))


class Sections(unittest.TestCase):
    def test_chapter_headings(self):
        t = "21.3.2 Full-Size Vertical\nbody text\n37.5 A-hr battery-only capacity\n21.4 Yagi Antennas\n21.5 This is a run-on sentence that keeps going and going on."
        self.assertEqual(handbook.chapter_headings(t, 21), [("21.3.2", "Full-Size Vertical"), ("21.4", "Yagi Antennas")])
        self.assertEqual(handbook.chapter_headings("Contents\n21.1 Antenna Basics", 21), [])

    def test_term_names(self):
        self.assertEqual(handbook.term_names("EFHW (End-Fed Half-Wave) antenna"), ["EFHW antenna", "End-Fed Half-Wave", "EFHW"])
        self.assertEqual(handbook.term_names("ft8"), ["ft8"])


class DailyAndLinks(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / T).mkdir(parents=True)
        (self.tmp / T / "Chapter 20.pdf").write_bytes(tiny_pdf([
            "Contents", "20.1 Transmission Line Basics", "Velocity factor velocity factor velocity factor here 20.2",
            "20.2 Choosing a Line", "see 20.1 Transmission Line Basics again"]))
        self.p = [mock.patch.object(handbook, "DB", self.tmp / "hb.db"), mock.patch.object(handbook, "base_dir", lambda: self.tmp)]
        for x in self.p:
            x.start()
        handbook._links.update(ts=0, key=None, map={})

    def tearDown(self):
        for x in self.p:
            x.stop()
        shutil.rmtree(self.tmp)

    @unittest.skipUnless(shutil.which("pdftotext"), "needs poppler")
    def test_daily_and_links(self):
        handbook.index(quiet=True)
        secs = handbook.sections()
        self.assertEqual([x["number"] for x in secs], ["20.1", "20.2"])   # the later cross-reference to 20.1 is not a new start
        d1 = handbook.daily(today="2026-11-17")
        self.assertEqual((d1["number"], d1["idx"], d1["total"]), ("20.1", 0, 2))
        self.assertEqual(handbook.daily(today="2026-11-17")["idx"], 0)          # same day: same section
        self.assertEqual(handbook.daily(today="2026-11-18")["number"], "20.2")  # a new day moves on one
        self.assertEqual(handbook.daily("next", today="2026-11-18")["number"], "20.1")   # wraps around
        self.assertEqual(handbook.daily("chapter", 20, today="2026-11-18")["number"], "20.1")
        m = handbook.links(["velocity factor", "transmission line basics", "pota"])
        self.assertEqual(m["velocity factor"]["page"], 3)               # three times on one page
        self.assertEqual(m["transmission line basics"]["heading"], "20.1 Transmission Line Basics")
        self.assertNotIn("pota", m)
        import agent
        r = agent.handbook_search("velocity factor")
        self.assertTrue(r["results"][0]["cite"].startswith("ARRL Handbook, ch. 20"))
        self.assertIn("Velocity factor", agent.handbook_page(r["results"][0]["doc"], r["results"][0]["page"])["text"])


class Ocr(unittest.TestCase):
    def test_no_tesseract_means_no_ocr(self):
        with mock.patch.object(handbook, "tesseract", return_value=None):
            self.assertEqual(handbook.ocr_pages(Path("/nonexistent.pdf"), 3), [])
            with self.assertRaises(SystemExit):
                handbook.ocr_missing()


class Privacy(unittest.TestCase):
    def test_share_ask_never_reads_the_handbook(self):
        import app
        import share
        self.assertNotIn("handbook", share.PUBLIC_API)
        with mock.patch.object(app.llm, "guard"), mock.patch.object(app.llm, "ask", return_value=("ok", {})), \
                mock.patch.object(handbook, "context", side_effect=AssertionError("handbook read on a share-path Ask")) as ctx:
            app.api_ask("what is velocity factor")                 # the share server's call: default handbook=False
            ctx.assert_not_called()
            ctx.side_effect, ctx.return_value = None, [{"cite": "ARRL Handbook, ch. 20", "doc": 1, "page": 3, "title": "x", "text": "vf"}]
            out = app.api_ask("what is velocity factor", handbook=True)
            self.assertEqual(out["sources"][-1]["n"], "H1")


if __name__ == "__main__":
    unittest.main()
