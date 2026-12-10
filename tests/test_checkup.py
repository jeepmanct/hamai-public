"""checkup.py offline: log warnings counted only since the last check-up, probes flag a missing meaning model, the summary line."""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import checkup


class Logs(unittest.TestCase):
    def test_only_new_lines_count(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "hamai-x.log")
        open(p, "w").write("ok\nsemantic index skipped: not installed\nsemantic index skipped: not installed\n")
        with mock.patch.object(checkup, "LOG_GLOB", os.path.join(d, "hamai-*.log")):
            got, pos = checkup.logs(time.time())
            self.assertEqual(got[0]["n"], 2)
            open(p, "a").write("FAIL feed 12: 429 Too Many Requests\nFAIL feed 13: 429 Too Many Requests\n")
            got, pos2 = checkup.logs(time.time(), pos)
            self.assertEqual([(x["n"], x["line"]) for x in got], [(2, "FAIL feed #: # Too Many Requests")])   # numbers blanked so they group
            open(p, "w").write("fresh\n")                              # rotated (smaller): read from the start
            self.assertEqual(checkup.logs(time.time(), pos2)[0], [])


class Probes(unittest.TestCase):
    def test_missing_model_is_a_problem(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.executescript("CREATE TABLE jobs(name TEXT, interval_s INT, last_start INT, last_end INT, last_exit INT, last_note TEXT, fails INT, runs INT);"
                          "CREATE TABLE items(id INTEGER PRIMARY KEY, published INT, fetched INT, group_id INT);"
                          "CREATE TABLE embeddings(item_id INTEGER PRIMARY KEY, vec BLOB); CREATE TABLE iono(measured TEXT);")
        now = int(time.time())
        con.execute("INSERT INTO jobs VALUES('collect', 1800, ?, ?, 1, 'boom', 3, 10)", (now - 100, now - 50))
        con.execute("INSERT INTO items VALUES(1, ?, ?, NULL)", (now - 3600, now - 3600))
        with mock.patch.object(checkup.db, "ROOT", checkup.Path(tempfile.mkdtemp())), mock.patch.object(checkup, "_port", return_value=True):
            got = {p["name"]: p for p in checkup.probes(con, now)}
        self.assertFalse(got["search by meaning"]["ok"])
        self.assertIn(".venv-embed missing", got["search by meaning"]["detail"])
        self.assertFalse(got["job collect"]["ok"])
        self.assertTrue(got["news collection"]["ok"])
        self.assertFalse(got["ionosonde readings"]["ok"])

    def test_summary(self):
        rep = {"problems": [{"name": "search by meaning", "detail": "model not installed"}], "sources": {"failing": [1, 2], "quiet_n": 0},
               "logs": [], "month": {"stories": 10, "merged": 1, "cost": 0.5, "cost_before": 0.25}}
        s = checkup.summary(rep)
        self.assertTrue(s.startswith("1 problem: search by meaning (model not installed)."))
        self.assertIn("2 feeds failing.", s)
        self.assertIn("$0.50 Claude ($0.25 the month before)", s)


if __name__ == "__main__":
    unittest.main()
