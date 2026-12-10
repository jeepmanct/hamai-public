#!/usr/bin/env python3
"""Source retirement: stop collecting (and paying to score) feeds that have stayed muted for weeks and gave you nothing.

  retire.py [--dry]     weekly from tune_sources.py (Mondays); --dry shows candidates only

Muting (tune_sources.py, leadtime.py) hides a feed but keeps collecting it so it can recover, which still costs scoring money and database space.
The tuner re-judges every muted feed each week and un-mutes any that start to qualify, so a feed that is STILL muted after MUTED_DAYS (28) in a row has
earned nothing for a month. It is then RETIRED: no more fetching. Never retired: official labs and research feeds, `protect`ed feeds, feeds you locked in
Admin, anything with a saved, noted, voted or followed story in the last 60 days, and anything you opened in the last 60 days. At most MAX_PER_RUN a week, and
you get one push naming them. Admin > Source quality shows them as "retired"; choosing any mode for one there brings it back (and locks your choice).
The default list in sources.json is untouched: a retirement belongs to this install only.
"""
import json
import sys
import time

import db

MUTED_DAYS, GRACE_DAYS, MAX_PER_RUN = 28, 60, 5
COST_PER_STORY = 0.0011      # measured enrich cost per story (costcheck.py, 2026-11-11), plus a little for dedupe/embedding


def ensure(con):
    if "retired" not in [r[1] for r in con.execute("PRAGMA table_info(sources)")]:
        con.execute("ALTER TABLE sources ADD COLUMN retired INTEGER DEFAULT 0")   # 1 = no longer fetched (see retire.py)
        con.commit()


def retired_names(con=None):
    own = con is None
    con = con or db.connect()
    try:
        ensure(con)
        return {r[0] for r in con.execute("SELECT name FROM sources WHERE retired=1")}
    finally:
        if own:
            con.close()


def track(con, now=None):
    """Remember when each source first looked muted (meta muted_since:<name>); forget ones that are no longer muted. -> {name: first seen}"""
    now = int(now or time.time())
    ensure(con)
    seen = {r[0][len("muted_since:"):]: int(float(r[1])) for r in con.execute("SELECT k, v FROM meta WHERE k LIKE 'muted_since:%'")}
    muted = {r["name"] for r in con.execute("SELECT name FROM sources WHERE tune='muted' AND retired=0")}
    for n in muted - set(seen):
        con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("muted_since:" + n, str(now)))
        seen[n] = now
    for n in set(seen) - muted:
        con.execute("DELETE FROM meta WHERE k=?", ("muted_since:" + n,))
        del seen[n]
    con.commit()
    return seen


def candidates(con, now=None):
    """[{name, kind, days, stories30, saving}] sources that qualify today, longest-muted first."""
    now = int(now or time.time())
    seen = track(con, now)
    feeds = json.load(open(db.ROOT / "sources.json"))
    protect = {f["name"] for src in ("feeds", "html_sources", "web_sources") for f in feeds.get(src, []) if f.get("protect")}
    since, grace = now - 30 * 86400, now - GRACE_DAYS * 86400
    out = []
    for r in con.execute("SELECT name, kind, tune_lock FROM sources WHERE tune='muted' AND retired=0"):
        n, days = r["name"], (now - seen.get(r["name"], now)) / 86400
        if days < MUTED_DAYS or r["kind"] in ("lab", "research") or n in protect or r["tune_lock"]:
            continue
        if _engaged(con, n, grace):
            continue
        n30 = con.execute("SELECT count(*) FROM items WHERE source=? AND fetched>=?", (n, since)).fetchone()[0]
        out.append({"name": n, "kind": r["kind"], "days": round(days), "stories30": n30, "saving": round(n30 * COST_PER_STORY, 3)})
    return sorted(out, key=lambda d: -d["days"])


def _engaged(con, name, since):
    """Any sign of life from you in the last 60 days: a saved/noted/voted story, an open, a followed topic."""
    q = lambda sql, *a: con.execute(sql, a).fetchone()[0]
    ids = "SELECT id FROM items WHERE source=?"
    if q("SELECT count(*) FROM items WHERE source=? AND saved=1", name):
        return True
    for table, col, tcol in (("feedback", "item_id", "ts"), ("notes", "item_id", "ts"), ("signals", "item_id", "ts")):
        try:
            if q(f"SELECT count(*) FROM {table} WHERE {col} IN ({ids}) AND {tcol}>=?", name, since):
                return True
        except Exception:
            pass
    try:
        if q(f"SELECT count(*) FROM clicks WHERE item_id IN ({ids}) AND day>=?", name, time.strftime("%Y-%m-%d", time.gmtime(since))):
            return True
    except Exception:
        pass
    try:
        follows = [t[0] for t in con.execute("SELECT term FROM follows")]
        for t in follows:
            if q("SELECT count(*) FROM items WHERE source=? AND published>=? AND (title LIKE ? OR tags LIKE ?)", name, since, f"%{t}%", f'%"{t}"%'):
                return True
    except Exception:
        pass
    return False


def run(con, apply=True, now=None):
    """-> list of candidate dicts that were (or with apply=False, would be) retired."""
    now = int(now or time.time())
    cand = candidates(con, now)[:MAX_PER_RUN]
    if apply:
        for c in cand:
            con.execute("UPDATE sources SET retired=1 WHERE name=?", (c["name"],))
            con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("retired_at:" + c["name"], str(now)))
            try:
                import ledger
                ledger.record(con, "retire", c["name"], f"stopped collecting {c['name']} (muted {c['days']} days; about ${c['saving']}/month of scoring saved)", now=now)
            except Exception:
                pass
            con.execute("DELETE FROM meta WHERE k=?", ("muted_since:" + c["name"],))
        con.commit()
    return cand


def restore(con, name):
    """Bring a retired source back: collected again, normal mode, and your choice is locked so the tuner does not mute it again next Monday."""
    ensure(con)
    if not con.execute("SELECT 1 FROM sources WHERE name=?", (name,)).fetchone():
        raise ValueError("unknown source")
    con.execute("UPDATE sources SET retired=0, tune='', tune_lock=1 WHERE name=?", (name,))
    con.execute("DELETE FROM meta WHERE k IN (?,?)", ("retired_at:" + name, "muted_since:" + name))
    con.commit()


def summary(con, days=30, now=None):
    """For the weekly report: how many were retired in the last `days`, and the estimated monthly saving."""
    now = int(now or time.time())
    ensure(con)
    names = [r[0][len("retired_at:"):] for r in con.execute("SELECT k, v FROM meta WHERE k LIKE 'retired_at:%' AND CAST(v AS REAL)>=?", (now - days * 86400,))]
    return {"names": names, "n": len(names)}


def main():
    dry = "--dry" in sys.argv
    con = db.connect()
    got = run(con, apply=not dry)
    for c in got:
        print(f"{'would retire' if dry else 'retired'} {c['name']}: muted {c['days']} days, {c['stories30']} stories/30 d (about ${c['saving']}/month)")
    if not got:
        print("no sources to retire")
    return got


if __name__ == "__main__":
    main()
