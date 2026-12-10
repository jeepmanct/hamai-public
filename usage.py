#!/usr/bin/env python3
"""Feature scoreboard and request timing (owner server only).

Every owner API request is counted per day and path (hits, errors, total and worst milliseconds), buffered in memory and flushed every FLUSH_SECS, so
logging adds no database write to a request. features() groups the paths into named features; slow() lists endpoints whose typical request is slow,
which the maintainer uses as evidence for a code fix.
"""
import threading
import time

import db

FLUSH_SECS = 30
SKIP = ("/api/pulse", "/api/signal", "/api/use", "/api/tabview")      # background polling and beacons: not something you chose to use
TAB_RE = __import__("re").compile(r"^[a-z0-9_]{1,24}$")
FEATURE_OF = (   # path prefix -> feature shown on the scoreboard (first match wins)
    ("/api/coach", "Coach"), ("/api/session", "Today's session"), ("/api/course", "Courses"), ("/api/recap", "Coach"), ("/api/levelfb", "Level buttons"),
    ("/api/verify", "Verify this"), ("/api/coverage", "Compare coverage"), ("/api/prediction", "Predictions"),
    ("/api/history", "History"), ("/api/self", "Self tab"), ("/api/glossary", "Glossary"), ("/api/ask", "Ask"), ("/api/agent", "Ask"),
    ("/api/today", "Today"), ("/api/items", "News / Top"), ("/api/trends", "Trends"), ("/api/start", "Start here"), ("/api/discover", "Discover"), ("/api/notes", "Notes"),
    ("/api/note", "Notes"), ("/api/reader", "Reader"), ("/api/saved", "Saved"), ("/api/explain", "Explain"), ("/api/vote", "Votes"), ("/api/later", "Read later"),
    ("/api/save", "Saved"), ("/api/learning", "Learning"), ("/api/health", "Health"), ("/api/admin", "Admin"), ("/api/share", "Sharing"), ("/api/weekly", "This week"),
    ("/api/policy", "Regulatory"), ("/api/field", "Organizations"), ("/api/bands", "Bands"), ("/api/timeline", "Timelines"), ("/api/charts", "Charts"), ("/api/stats", "Charts"),
)
SCHEMA = "CREATE TABLE IF NOT EXISTS uselog (day TEXT NOT NULL, path TEXT NOT NULL, n INTEGER DEFAULT 0, errs INTEGER DEFAULT 0, ms_sum INTEGER DEFAULT 0, ms_max INTEGER DEFAULT 0, PRIMARY KEY (day, path));"

_buf, _lock, _last = {}, threading.Lock(), [time.time()]


def tab_view(tab, now=None):
    """Record that a tab was opened (the page sends this once per tab visit). Returns False for a malformed name."""
    if not TAB_RE.match(tab or ""):
        return False
    day = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
    with _lock:
        b = _buf.setdefault((day, "/api/tab/" + tab), [0, 0, 0, 0])
        b[0] += 1
    return True


def tab_views(con, days=28, now=None):
    """{'views': {tab: opens in the window}, 'since': first day tab views were recorded, 'tracked_days': days since then, 'days': window}."""
    con.executescript(SCHEMA)
    now = now or time.time()
    since = time.strftime("%Y-%m-%d", time.localtime(now - days * 86400))
    views = {r["path"][len("/api/tab/"):]: r["n"] for r in con.execute("SELECT path, sum(n) n FROM uselog WHERE path LIKE '/api/tab/%' AND day>=? GROUP BY path", (since,))}
    first = con.execute("SELECT min(day) FROM uselog WHERE path LIKE '/api/tab/%'").fetchone()[0]
    tracked = int((time.mktime(time.strptime(time.strftime("%Y-%m-%d", time.localtime(now)), "%Y-%m-%d")) - time.mktime(time.strptime(first, "%Y-%m-%d"))) // 86400) + 1 if first else 0
    return {"views": views, "since": first or "", "tracked_days": tracked, "days": days}


def feature_of(path):
    if path.startswith("/api/tab/"):
        return ""      # tab views are reported by tab_views(), not as a feature
    return next((f for p, f in FEATURE_OF if path.startswith(p)), "")


def hit(path, ms, error=False, now=None):
    if not path.startswith("/api/") or path.startswith(SKIP):
        return
    if len(path) > 60 or (not feature_of(path) and not path.startswith("/api/tab/")):
        path = "/api/other"      # unknown or odd paths share one row, so random requests cannot grow the table
    day = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
    with _lock:
        b = _buf.setdefault((day, path), [0, 0, 0, 0])
        b[0] += 1
        b[1] += bool(error)
        b[2] += int(ms)
        b[3] = max(b[3], int(ms))
        due = time.time() - _last[0] >= FLUSH_SECS
    if due:
        flush()


def flush(con=None):
    with _lock:
        items, _buf_copy = list(_buf.items()), None
        _buf.clear()
        _last[0] = time.time()
    if not items:
        return 0
    own = con is None
    con = con or db.connect()
    try:
        con.executescript(SCHEMA)
        for (day, path), (n, errs, ms, mx) in items:
            con.execute("INSERT INTO uselog(day,path,n,errs,ms_sum,ms_max) VALUES(?,?,?,?,?,?) ON CONFLICT(day,path) DO UPDATE SET "
                        "n=n+excluded.n, errs=errs+excluded.errs, ms_sum=ms_sum+excluded.ms_sum, ms_max=max(ms_max, excluded.ms_max)", (day, path, n, errs, ms, mx))
        con.commit()
    finally:
        if own:
            con.close()
    return len(items)


def features(con, now=None, days=28):
    """[{feature, week, month, last, errors, trend}] busiest first, plus the named features that were never used in the window."""
    con.executescript(SCHEMA)
    now = now or time.time()
    day = lambda back: time.strftime("%Y-%m-%d", time.localtime(now - back * 86400))
    rows = con.execute("SELECT day, path, n, errs FROM uselog WHERE day>=?", (day(days),)).fetchall()
    agg = {}
    for r in rows:
        f = feature_of(r["path"])
        if not f:
            continue
        a = agg.setdefault(f, {"feature": f, "week": 0, "prior": 0, "month": 0, "last": "", "errors": 0})
        a["month"] += r["n"]
        a["errors"] += r["errs"]
        if r["day"] >= day(7):
            a["week"] += r["n"]
        elif r["day"] >= day(14):
            a["prior"] += r["n"]
        a["last"] = max(a["last"], r["day"])
    out = sorted(agg.values(), key=lambda a: (-a["month"], a["feature"]))
    for a in out:
        a["trend"] = "new" if a["week"] and not a["prior"] else "up" if a["week"] > a["prior"] * 1.5 else "down" if a["week"] < a["prior"] * 0.5 else "flat"
        a.pop("prior")
    known = {f for _, f in FEATURE_OF}
    return {"used": out, "unused": sorted(known - {a["feature"] for a in out}), "days": days, "since": con.execute("SELECT min(day) FROM uselog").fetchone()[0] or ""}


def slow(con, now=None, days=7, min_hits=5, p_ms=1500):
    """Endpoints whose average request over the window is slow: [{path, n, avg_ms, max_ms}] worst first."""
    con.executescript(SCHEMA)
    since = time.strftime("%Y-%m-%d", time.localtime((now or time.time()) - days * 86400))
    rows = con.execute("SELECT path, sum(n) n, sum(ms_sum) s, max(ms_max) mx FROM uselog WHERE day>=? GROUP BY path HAVING n>=?", (since, min_hits)).fetchall()
    out = [{"path": r["path"], "n": r["n"], "avg_ms": round(r["s"] / r["n"]), "max_ms": r["mx"]} for r in rows if r["s"] / r["n"] >= p_ms]
    return sorted(out, key=lambda x: -x["avg_ms"])
