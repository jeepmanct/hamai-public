#!/usr/bin/env python3
"""Pushes for the DX watch list and for new FCC amateur radio documents.

  radioalerts.py [--dry]     cron: every 10 minutes

DX watch: a list of calls, prefixes or countries (set on the Bands tab, kept in meta 'dxwatch'). A term ending in * is a
call prefix (VK9*), a term with a digit is a call sign (3Y0L, also matching 3Y0L/P), anything else is looked for in the
country or park location. Spots come from spots.py (DX Summit and POTA). One push per call and band every 6 hours.
FCC: stories the collector stored from the Federal Register since this was first run.
"""
import json
import re
import sys
import time
import tomllib
from datetime import datetime, timezone

import db
import spots
import watch

AGAIN_S, MAX_TERMS, MAX_PUSH, FRESH_S = 6 * 3600, 40, 5, 45 * 60
REG_SOURCE = "FCC filings (Federal Register)"


def clean(terms):
    out = []
    for t in terms if isinstance(terms, list) else []:
        t = " ".join(str(t).split())[:30]
        if len(t.rstrip("*")) >= 2 and re.fullmatch(r"[A-Za-z0-9 ./'-]+\*?", t) and t.lower() not in [x.lower() for x in out]:
            out.append(t)
    return out[:MAX_TERMS]


def get_terms(con):
    r = con.execute("SELECT v FROM meta WHERE k='dxwatch'").fetchone()
    return json.loads(r[0]) if r else []


def set_terms(con, terms):
    terms = clean(terms)
    con.execute("INSERT OR REPLACE INTO meta VALUES('dxwatch', ?)", (json.dumps(terms),))
    con.commit()
    return terms


def match(term, spot):
    t, call = term.upper(), (spot.get("call") or "").upper()
    if t.endswith("*"):
        return call.startswith(t[:-1])
    if re.search(r"\d", t):
        return t == call or t in call.split("/")
    place = f"{spot.get('country') or ''} {spot.get('where') or ''} {spot.get('name') or ''}"
    return bool(re.search(r"\b" + re.escape(t) + r"\b", place, re.I))


def history(con, now=None):
    """Watched spots seen in the last 24 hours, newest first (for the daily email)."""
    r = con.execute("SELECT v FROM meta WHERE k='dxlog'").fetchone()
    cut = (now or time.time()) - 86400
    return [e for e in (json.loads(r[0]) if r else []) if e["ts"] >= cut]


def remember(con, due, now):
    log = [{"ts": now, "text": msg} for _, _, msg in due] + history(con, now)
    con.execute("INSERT OR REPLACE INTO meta VALUES('dxlog', ?)", (json.dumps(log[:100]),))
    con.commit()


def recent(spot, now):
    try:
        at = datetime.fromisoformat(spot["time"]).replace(tzinfo=timezone.utc).timestamp()
    except (KeyError, ValueError):
        return True
    return now - at <= FRESH_S


def dx_due(data, terms, sent, now):
    """[(key, title, message)] newest first; one per call and band, skipping those sent in the last AGAIN_S."""
    out, keys = [], set()
    for s in sorted(data.get("dx", []) + data.get("pota", []), key=lambda s: s.get("time", ""), reverse=True):
        term = next((t for t in terms if match(t, s)), None)
        key = f"dxw:{(s.get('call') or '').upper()}:{s.get('band')}"
        if not term or not s.get("band") or key in keys or now - sent.get(key, 0) < AGAIN_S or not recent(s, now):
            continue
        keys.add(key)
        where = s.get("country") or " ".join(x for x in (s.get("ref"), s.get("name")) if x)
        msg = f"{s['call']} on {s['khz']:g} kHz {s.get('mode') or ''} {where}. Spotted {s.get('time', '')[11:16]}Z by {s.get('spotter') or '?'}. {s.get('note') or ''}"
        out.append((key, f"DX: {s['call']} on {s['band']} (watching {term})", " ".join(msg.split())))
    return out


def main(dry=False):
    cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    con = db.connect()
    now = int(time.time())
    terms = get_terms(con)
    if terms:
        sent = {r[0]: int(r[1]) for r in con.execute("SELECT k, v FROM meta WHERE k LIKE 'dxw:%'")}
        due = dx_due(spots.get(), terms, sent, now)
        if due and not dry:
            remember(con, due[:MAX_PUSH], now)
        for key, title, msg in due[:MAX_PUSH]:
            if dry:
                print(title, "|", msg)
                continue
            con.execute("DELETE FROM meta WHERE k=?", (key,))
            watch.notify(cfg, key, title, msg, con, tags=["satellite"], kind="dx")
        con.execute("DELETE FROM meta WHERE k LIKE 'dxw:%' AND CAST(v AS INTEGER) < ?", (now - AGAIN_S,))
        print(f"dx watch: {len(terms)} terms, {len(due)} new spots")
    else:
        print("dx watch: nothing on the list")
    row = con.execute("SELECT v FROM meta WHERE k='regwatch_since'").fetchone()
    if not row:   # first run: what is already there is not news
        if not dry:
            con.execute("INSERT INTO meta VALUES('regwatch_since', ?)", (str(now),))
            con.commit()
        return
    for r in con.execute("SELECT id, title, url FROM items WHERE source=? AND fetched>? AND published>?", (REG_SOURCE, int(row[0]), now - 14 * 86400)).fetchall():
        if dry:
            print("FCC:", r["title"])
        else:
            watch.notify(cfg, f"reg:{r['id']}", "FCC amateur radio filing", r["title"], con, tags=["scroll"], kind="regulatory", click=r["url"])
    con.commit()


if __name__ == "__main__":
    main("--dry" in sys.argv)
