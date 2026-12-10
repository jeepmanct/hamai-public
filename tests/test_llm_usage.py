import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import llm


class Conn:
    """A stand-in connection: the first `fail` inserts raise 'database is locked'."""
    def __init__(self, store, fail):
        self.store, self.fail = store, fail

    def execute(self, *a):
        pass

    def executemany(self, sql, rows):
        if self.store["fail"] > 0:
            self.store["fail"] -= 1
            raise sqlite3.OperationalError("database is locked")
        self.store["rows"].extend(rows)

    def commit(self):
        pass

    def close(self):
        self.store["closed"] += 1


class LogUsage(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.spool = Path(d.name) / "spool.jsonl"
        self.store = {"fail": 0, "rows": [], "closed": 0}
        for p in (mock.patch.object(llm, "USAGE_SPOOL", self.spool), mock.patch.object(llm.time, "sleep"),
                  mock.patch.object(llm.db, "connect", side_effect=lambda: Conn(self.store, 0))):
            p.start()
            self.addCleanup(p.stop)

    def log(self, purpose="t"):
        llm.log_usage(purpose, "claude-haiku-5-5", {"input_tokens": 1000, "output_tokens": 100})

    def test_normal_write(self):
        self.log()
        self.assertEqual(len(self.store["rows"]), 1)
        self.assertFalse(self.spool.exists())

    def test_retries_a_locked_database_then_succeeds(self):
        self.store["fail"] = 2
        self.log()
        self.assertEqual([r[1] for r in self.store["rows"]], ["t"])
        self.assertEqual(self.store["closed"], 3)                      # every attempt's connection is closed
        self.assertFalse(self.spool.exists())
        self.assertEqual(llm.time.sleep.call_count, 2)

    def test_stays_locked_spools_instead_of_raising_then_replays(self):
        self.store["fail"] = 99
        self.log("first")                                              # must not raise
        self.assertEqual(len(self.spool.read_text().splitlines()), 1)
        self.assertEqual(self.store["rows"], [])
        self.store["fail"] = 0
        self.log("second")
        self.assertEqual([r[1] for r in self.store["rows"]], ["first", "second"])   # spooled row replayed in order, once
        self.assertFalse(self.spool.exists())

    def test_other_database_errors_still_raise(self):
        with mock.patch.object(Conn, "executemany", side_effect=sqlite3.OperationalError("no such table: usage")):
            with self.assertRaises(sqlite3.OperationalError):
                self.log()


if __name__ == "__main__":
    unittest.main()
