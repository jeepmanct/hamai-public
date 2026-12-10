#!/usr/bin/env python3
"""Implicit reading signals from the owner's browser: which stories were opened, how long you were away reading them, which were actually on screen.

  open   you clicked a story link (kept apart from `clicks`, which holds ONLY invited readers' opens and feeds the digest's Readers' picks)
  dwell  seconds between leaving for the story and coming back to the hub (3 s - 1 h; only counted after an open in the last 6 h)
  shown  the card was on screen for a moment (one row per story per day), so 'shown but never opened' can be told from 'never seen'

Only index.html in owner mode sends these (POST /api/signal, owner-only; share links never do). Nothing here changes a score by itself:
feedback.py treats 'opened and read for 30 s+' like a thumbs-up for taste affinities, taste.py and learning.py use the rest.
"""
import time

import db

KINDS = ("open", "dwell", "shown")
MAX_EVENTS = 100
READ_SECS = 30          # away at least this long after opening = you read it
DWELL_MIN, DWELL_MAX = 3, 3600

SCHEMA = """CREATE TABLE IF NOT EXISTS signals (item_id INTEGER NOT NULL, ts INTEGER NOT NULL, kind TEXT NOT NULL, val INTEGER DEFAULT 0, day TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS signals_item ON signals(item_id, kind);
CREATE INDEX IF NOT EXISTS signals_kind_ts ON signals(kind, ts);"""


def ensure(con):
    con.executescript(SCHEMA)


def record(con, events, now=None):
    """Store a batch of {id, kind, val}. Unknown stories and malformed events are skipped. Returns how many were kept."""
    now = now or int(time.time())
    ensure(con)
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    kept = 0
    for e in (events or [])[:MAX_EVENTS]:
        try:
            iid, kind, val = int(e["id"]), str(e["kind"]), int(e.get("val", 0) or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if kind not in KINDS or not con.execute("SELECT 1 FROM items WHERE id=?", (iid,)).fetchone():
            continue
        if kind == "dwell":
            if not DWELL_MIN <= val <= DWELL_MAX or not con.execute("SELECT 1 FROM signals WHERE item_id=? AND kind='open' AND ts>?", (iid, now - 6 * 3600)).fetchone():
                continue
        if kind == "shown":
            if con.execute("SELECT 1 FROM signals WHERE item_id=? AND kind='shown' AND day=?", (iid, day)).fetchone():
                continue
        con.execute("INSERT INTO signals VALUES(?,?,?,?,?)", (iid, now, kind, val if kind == "dwell" else 0, day))
        kept += 1
    con.commit()
    return kept


def per_item(con, since):
    """{item_id: {'opens': n, 'dwell': best seconds, 'shown': days shown}} for signals since `since`."""
    ensure(con)
    out = {}
    for r in con.execute("SELECT item_id, kind, count(*) n, max(val) best FROM signals WHERE ts>=? GROUP BY item_id, kind", (since,)):
        d = out.setdefault(r["item_id"], {"opens": 0, "dwell": 0, "shown": 0})
        if r["kind"] == "open":
            d["opens"] = r["n"]
        elif r["kind"] == "dwell":
            d["dwell"] = r["best"] or 0
        else:
            d["shown"] = r["n"]
    return out


def read_ids(con, since):
    """Stories you opened and stayed away from for READ_SECS or more: a quiet 'liked it'."""
    return {i for i, d in per_item(con, since).items() if d["dwell"] >= READ_SECS}
