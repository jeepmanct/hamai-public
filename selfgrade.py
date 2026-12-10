#!/usr/bin/env python3
"""Self-graded importance: score the scorer with what happened next, so it can be checked without you rating anything.

Outcome = how many different outlets covered the same story (the duplicate group dedupe.py builds) by the time the story was 1.5-3 days old. dedupe.py groups
the last 5 days (a Haiku pass over the newest stories plus an embedding pass that Haiku confirms), so snapshot_coverage() records the count when a story is 36-72 hours
old; grading then uses the recorded counts (stories up to 35 days old). Before the embedding pass existed only the newest ~20 hours were grouped, so earlier counts
(recorded 10-18 hours after publication) understated coverage; refresh_coverage() re-measures them once.
That is compared with the 1-5 importance the scorer gave at the time:
  rho         rank correlation between importance and outlet count (1 = the scorer ranks like the world did)
  by_score    per importance level: stories, average outlets, share covered by 3+ outlets
  big_recall  of the stories 6+ outlets covered, how many the scorer gave 4-5
  under       stories the world covered widely but the scorer rated 1-2 (possible misses)
  over        stories rated 4-5 that nobody else picked up (possible over-rating), excluding organizations' own posts and technical/research feeds
Caveats: outlet count rewards news that many sites rewrite, so vendor announcements look bigger than a deep technical post. It is a second opinion
next to your ratings, not a replacement. Snapshots are stored weekly so the trend is visible.
"""
import json
import time

import db

SNAP_MIN_H, SNAP_MAX_H, MAX_AGE_DAYS = 36, 72, 35
BIG, SOME = 6, 3
SCHEMA = ("CREATE TABLE IF NOT EXISTS selfgrade (week TEXT PRIMARY KEY, ts INTEGER NOT NULL, n INTEGER NOT NULL, rho REAL, body TEXT NOT NULL);"
          "CREATE TABLE IF NOT EXISTS cov_snap (item_id INTEGER PRIMARY KEY, outlets INTEGER NOT NULL, ts INTEGER NOT NULL);")


def ensure(con):
    con.executescript(SCHEMA)


def _ranks(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r, i = [0.0] * len(xs), 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return r


def spearman(xs, ys):
    if len(xs) < 3 or len(set(xs)) < 2 or len(set(ys)) < 2:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return round(num / den, 3) if den else None


def snapshot_coverage(con, now=None):
    """Record the outlet count of every scored story head that is 36-72 hours old and not yet recorded. Returns how many were recorded."""
    ensure(con)
    now = now or int(time.time())
    rows = con.execute("SELECT id FROM items WHERE enriched=2 AND importance>0 AND published BETWEEN ? AND ? AND (group_id IS NULL OR group_id=id) "
                       "AND id NOT IN (SELECT item_id FROM cov_snap)", (now - SNAP_MAX_H * 3600, now - SNAP_MIN_H * 3600)).fetchall()
    for r in rows:
        n = con.execute("SELECT count(DISTINCT source) FROM items WHERE id=? OR group_id=?", (r["id"], r["id"])).fetchone()[0]
        con.execute("INSERT OR IGNORE INTO cov_snap(item_id,outlets,ts) VALUES(?,?,?)", (r["id"], max(1, n), now))
    con.commit()
    return len(rows)


def refresh_coverage(con, now=None, max_age_days=5):
    """Re-measure recorded counts from the groups as they stand now, for stories at least SNAP_MIN_H old (older ones have no groups to count). Returns how many rows changed."""
    ensure(con)
    now = now or int(time.time())
    n = 0
    for r in con.execute("SELECT c.item_id, c.outlets FROM cov_snap c JOIN items i ON i.id=c.item_id WHERE i.published BETWEEN ? AND ?",
                         (now - max_age_days * 86400, now - SNAP_MIN_H * 3600)).fetchall():
        k = max(1, con.execute("SELECT count(DISTINCT source) FROM items WHERE id=? OR group_id=?", (r["item_id"], r["item_id"])).fetchone()[0])
        if k != r["outlets"]:
            con.execute("UPDATE cov_snap SET outlets=?, ts=? WHERE item_id=?", (k, now, r["item_id"]))
            n += 1
    con.commit()
    return n


def cohort(con, now=None):
    """[(row, outlets)] for scored story heads with a recorded outlet count, up to MAX_AGE_DAYS old."""
    ensure(con)
    now = now or int(time.time())
    rows = con.execute("SELECT i.id,i.title,i.url,i.source,i.kind,i.status,i.importance,i.published,c.outlets FROM cov_snap c JOIN items i ON i.id=c.item_id "
                       "WHERE i.enriched=2 AND i.importance>0 AND i.published>=?", (now - MAX_AGE_DAYS * 86400,)).fetchall()
    return [(r, r["outlets"]) for r in rows]


def grade(con, now=None, listing=6):
    rows = cohort(con, now)
    if len(rows) < 20:
        return {"ready": False, "n": len(rows), "need": 20}
    imps = [r["importance"] for r, _ in rows]
    outs = [n for _, n in rows]
    by = {}
    for r, n in rows:
        b = by.setdefault(r["importance"], {"score": r["importance"], "n": 0, "outlets": 0, "some": 0})
        b["n"] += 1
        b["outlets"] += n
        b["some"] += n >= SOME
    by_score = [{"score": b["score"], "n": b["n"], "avg_outlets": round(b["outlets"] / b["n"], 2), "covered3": round(100 * b["some"] / b["n"])} for b in sorted(by.values(), key=lambda x: x["score"])]
    big = [(r, n) for r, n in rows if n >= BIG]
    own_voice = lambda r: r["kind"] in ("lab", "research") or r["status"] == "official"
    card = lambda r, n: {"id": r["id"], "title": r["title"], "url": r["url"], "source": r["source"], "score": r["importance"], "outlets": n}
    return {"ready": True, "n": len(rows), "rho": spearman(imps, outs), "by_score": by_score,
            "big": len(big), "big_recall": round(100 * sum(1 for r, _ in big if r["importance"] >= 4) / len(big)) if big else None,
            "under": [card(r, n) for r, n in sorted(((r, n) for r, n in big if r["importance"] <= 2), key=lambda x: -x[1])[:listing]],
            "over": [card(r, n) for r, n in sorted(((r, n) for r, n in rows if r["importance"] >= 4 and n == 1 and not own_voice(r)), key=lambda x: -x[0]["published"])[:listing]]}


def snapshot(con, now=None):   # weekly trend point
    """Store this week's grade (once per ISO week) and return the trend [(week, n, rho)] oldest first."""
    ensure(con)
    now = now or int(time.time())
    week = time.strftime("%G-W%V", time.localtime(now))
    if not con.execute("SELECT 1 FROM selfgrade WHERE week=?", (week,)).fetchone():
        g = grade(con, now, listing=0)
        if g["ready"]:
            con.execute("INSERT INTO selfgrade(week,ts,n,rho,body) VALUES(?,?,?,?,?)", (week, now, g["n"], g["rho"], json.dumps({k: g[k] for k in ("by_score", "big", "big_recall")})))
            con.commit()
    return [{"week": r["week"], "n": r["n"], "rho": r["rho"]} for r in con.execute("SELECT week,n,rho FROM selfgrade ORDER BY week DESC LIMIT 12")][::-1]
