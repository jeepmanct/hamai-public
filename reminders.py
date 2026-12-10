#!/usr/bin/env python3
"""ntfy reminders for the contests and DXpeditions you follow.

  reminders.py      cron: every 20 min

A follow is a free-text term (Follow button on a story or topic). A contest whose name contains a followed term is announced
when it is live or starts within 90 minutes; a DXpedition whose call, place or notes contain one is announced the day before
its dates begin (or when first seen already under way). Each one is sent once, through notifier.py (kind "onair").
"""
import time
import tomllib
from datetime import datetime, timedelta, timezone

import db
import onair
import watch

CONTEST_LEAD = timedelta(minutes=90)


def matches(terms, *texts):
    blob = " ".join(t for t in texts if t).lower()
    return next((t for t in terms if t and t.lower() in blob), None)


def due(data, terms, now):
    """[(key, title, message, url)] for followed events that should be announced now."""
    out = []
    for c in data.get("contests", []):
        term = matches(terms, c["name"])
        if not term:
            continue
        start = datetime.strptime(c["start"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc)
        if not (c["live"] or start - now <= CONTEST_LEAD):
            continue
        when = "is on now" if c["live"] else "starts " + c["start"][11:16] + "Z"
        note = f" ({c['note']})" if c.get("note") else ""
        out.append((f"onair:c:{c['name']}:{c['start']}", f"Contest: {c['name']}", f"{c['name']}{note} {when}. Follows: {term}. {c['when']}", c.get("url")))
    today = now.strftime("%Y-%m-%d")
    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    for d in data.get("dxpeditions", []):
        term = matches(terms, d["call"], d["where"], d.get("info"))
        if not term or d["end"] < today or d["start"] > tomorrow:
            continue
        when = "is on the air" if d["live"] else "starts " + d["start"]
        qsl = f" QSL via {d['qsl']}." if d.get("qsl") else ""
        out.append((f"onair:d:{d['call']}:{d['start']}", f"DXpedition: {d['call']} ({d['where']})", f"{d['call']} from {d['where']} {when} ({d['dates']}).{qsl} Follows: {term}.", d.get("url")))
    return out


def main():
    cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    con = db.connect()
    terms = [r[0] for r in con.execute("SELECT term FROM follows")]
    if not terms:
        print("no follows, nothing to remind")
        return
    data = onair.get()
    for key, title, msg, url in due(data, terms, datetime.now(timezone.utc)):
        watch.notify(cfg, key, title, msg, con, tags=["radio"], kind="onair", click=url or None)
    # forget keys of events that are over so the table does not grow
    cutoff = int(time.time()) - 90 * 86400
    con.execute("DELETE FROM meta WHERE k LIKE 'onair:%' AND CAST(v AS INTEGER) < ?", (cutoff,))
    con.commit()


if __name__ == "__main__":
    main()
