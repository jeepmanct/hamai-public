import json
import sqlite3
import unittest
from unittest import mock

import retire

NOW = 2_000_000_000
DAY = 86400


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE sources (name TEXT PRIMARY KEY, kind TEXT, tune TEXT DEFAULT '', tune_lock INTEGER DEFAULT 0, retired INTEGER DEFAULT 0);
        CREATE TABLE items (id INTEGER PRIMARY KEY, source TEXT, title TEXT DEFAULT '', tags TEXT DEFAULT '[]', published INTEGER, fetched INTEGER, saved INTEGER DEFAULT 0);
        CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE feedback (item_id INTEGER, vote INTEGER, ts INTEGER);
        CREATE TABLE follows (term TEXT);""")
    return con


def add(con, name, kind="news", tune="muted", lock=0, stories=5):
    con.execute("INSERT INTO sources(name,kind,tune,tune_lock) VALUES(?,?,?,?)", (name, kind, tune, lock))
    for i in range(stories):
        con.execute("INSERT INTO items(source,published,fetched) VALUES(?,?,?)", (name, NOW - i * DAY, NOW - i * DAY))


class Retire(unittest.TestCase):
    def setUp(self):
        p = mock.patch("retire.json.load", return_value={"feeds": [{"name": "Kept", "protect": True}], "html_sources": []})
        p.start()
        self.addCleanup(p.stop)
        p2 = mock.patch("builtins.open", mock.mock_open(read_data="{}"))   # sources.json is stubbed by json.load above
        p2.start()
        self.addCleanup(p2.stop)

    def test_needs_four_weeks_muted_in_a_row(self):
        con = mem()
        add(con, "Noisy")
        self.assertEqual(retire.candidates(con, NOW), [])                      # first sight: starts the clock
        self.assertEqual(retire.candidates(con, NOW + 27 * DAY), [])
        got = retire.candidates(con, NOW + 29 * DAY)
        self.assertEqual([c["name"] for c in got], ["Noisy"])
        self.assertGreater(got[0]["saving"], 0)

    def test_clock_resets_when_a_source_recovers(self):
        con = mem()
        add(con, "Flaky")
        retire.candidates(con, NOW)
        con.execute("UPDATE sources SET tune='' WHERE name='Flaky'")
        retire.candidates(con, NOW + 20 * DAY)                                  # un-muted by the tuner: forgotten
        con.execute("UPDATE sources SET tune='muted' WHERE name='Flaky'")
        retire.candidates(con, NOW + 21 * DAY)
        self.assertEqual(retire.candidates(con, NOW + 40 * DAY), [])            # only 19 days since it was muted again

    def test_protected_labs_locked_and_engaged_sources_are_kept(self):
        con = mem()
        add(con, "Kept")                    # protect: true in sources.json
        add(con, "Lab", kind="lab")
        add(con, "Locked", lock=1)
        add(con, "Saved")
        con.execute("UPDATE items SET saved=1 WHERE source='Saved' AND id=(SELECT min(id) FROM items WHERE source='Saved')")
        add(con, "Voted")
        con.execute("INSERT INTO feedback SELECT id, 1, ? FROM items WHERE source='Voted' LIMIT 1", (NOW + 10 * DAY,))
        add(con, "Followed")
        con.execute("INSERT INTO follows VALUES('claude')")
        con.execute("UPDATE items SET title='Claude ships' WHERE source='Followed'")
        add(con, "Plain")
        retire.candidates(con, NOW)
        names = [c["name"] for c in retire.candidates(con, NOW + 30 * DAY)]
        self.assertEqual(names, ["Plain"])

    def test_run_retires_with_a_cap_and_restore_brings_it_back(self):
        con = mem()
        for i in range(8):
            add(con, f"S{i}")
        retire.candidates(con, NOW)
        got = retire.run(con, apply=True, now=NOW + 30 * DAY)
        self.assertEqual(len(got), retire.MAX_PER_RUN)
        self.assertEqual(len(retire.retired_names(con)), retire.MAX_PER_RUN)
        self.assertEqual(retire.summary(con, 30, NOW + 31 * DAY)["n"], retire.MAX_PER_RUN)
        name = got[0]["name"]
        retire.restore(con, name)
        row = con.execute("SELECT retired, tune, tune_lock FROM sources WHERE name=?", (name,)).fetchone()
        self.assertEqual(tuple(row), (0, "", 1))                               # collected again, normal, and the tuner will not mute it again
        with self.assertRaises(ValueError):
            retire.restore(con, "nope")


if __name__ == "__main__":
    unittest.main()
