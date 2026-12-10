import sqlite3
import time
import unittest

import signals


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""CREATE TABLE items (id INTEGER PRIMARY KEY, source TEXT DEFAULT 'S', tags TEXT DEFAULT '[]', published INTEGER DEFAULT 0);
        CREATE TABLE clicks (item_id INTEGER NOT NULL, day TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (item_id, day));""")
    con.executemany("INSERT INTO items(id) VALUES(?)", [(1,), (2,), (3,)])
    return con


class Record(unittest.TestCase):
    def test_your_opens_never_enter_the_readers_clicks_table(self):
        con = mem()
        self.assertEqual(signals.record(con, [{"id": 1, "kind": "open"}, {"id": 1, "kind": "open"}]), 2)
        self.assertEqual(con.execute("SELECT count(*) FROM clicks").fetchone()[0], 0)      # clicks = invited readers only (digest 'Readers picks')

    def test_dwell_needs_a_recent_open_and_a_sane_duration(self):
        con = mem()
        now = int(time.time())
        self.assertEqual(signals.record(con, [{"id": 1, "kind": "dwell", "val": 60}], now), 0)            # never opened
        signals.record(con, [{"id": 1, "kind": "open"}], now - 100)
        self.assertEqual(signals.record(con, [{"id": 1, "kind": "dwell", "val": 2}], now), 0)             # bounced straight back
        self.assertEqual(signals.record(con, [{"id": 1, "kind": "dwell", "val": 99999}], now), 0)         # left the tab open overnight
        self.assertEqual(signals.record(con, [{"id": 1, "kind": "dwell", "val": 90}], now), 1)
        self.assertEqual(signals.record(con, [{"id": 1, "kind": "dwell", "val": 90}], now + 7 * 3600), 0)  # open is older than 6 h by then

    def test_shown_is_once_per_story_per_day(self):
        con = mem()
        now = int(time.time())
        self.assertEqual(signals.record(con, [{"id": 2, "kind": "shown"}, {"id": 2, "kind": "shown"}], now), 1)
        self.assertEqual(signals.record(con, [{"id": 2, "kind": "shown"}], now + 60), 0)
        self.assertEqual(signals.record(con, [{"id": 2, "kind": "shown"}], now + 86400 + 60), 1)

    def test_bad_input_is_skipped_not_fatal(self):
        con = mem()
        bad = [{"id": 99, "kind": "open"}, {"id": "x", "kind": "open"}, {"kind": "open"}, {"id": 1, "kind": "hack"}, "nope", None, {"id": 1, "kind": "open"}]
        self.assertEqual(signals.record(con, bad), 1)
        self.assertEqual(signals.record(con, None), 0)
        self.assertEqual(signals.record(con, [{"id": 1, "kind": "shown"}] * 500), 1)       # capped at MAX_EVENTS, deduped anyway

    def test_per_item_and_read_ids(self):
        con = mem()
        now = int(time.time())
        signals.record(con, [{"id": 1, "kind": "open"}, {"id": 2, "kind": "open"}, {"id": 3, "kind": "shown"}], now)
        signals.record(con, [{"id": 1, "kind": "dwell", "val": 45}, {"id": 2, "kind": "dwell", "val": 10}], now)
        d = signals.per_item(con, now - 10)
        self.assertEqual((d[1]["opens"], d[1]["dwell"], d[3]["shown"]), (1, 45, 1))
        self.assertEqual(signals.read_ids(con, now - 10), {1})                              # 45 s counts as read, 10 s does not


if __name__ == "__main__":
    unittest.main()
