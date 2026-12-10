#!/usr/bin/env python3
"""Did the things the hub added to itself turn out useful?  (outcome tracking for Discover accepts)

  outcomes.py [--apply]     called by triage.py each Sunday; --apply lets it demote sources that proved poor

For every Discover accept that has had time to show results it records one row in `outcomes` (latest wins) with a verdict:
  Sources (kind=source, matched to sources.json by feed URL):
    early  fewer than MIN_STORIES stories on the current rubric scale, or accepted under MIN_AGE_DAYS ago: too soon to judge
    silent nothing collected in SILENT_DAYS (dead or very slow feed): reported only
    good   you engaged with a story (saved, thumbs-up, read, opened), or 25%+ rated 4-5, or the average beats the hub's by 0.3
    poor   POOR_MIN+ stories, average 0.3 under the hub's, none rated 4-5, no engagement: --apply mutes it (reversible in Admin > Source quality)
    ok     everything else
  Followed names (model / agent / obscure / dataset accepts that created a follow):
    active / unused (nothing mentioned it in UNUSED_DAYS): reported only, the follow is never removed automatically
The verdicts are evidence for triage.py: they are shown to the rule-learning step and label its hold-out set (see triage.holdout).
Only stories fetched after meta rubric_since count, so the old and new importance scales never mix.
"""
import json
import re
import sys
import time

import db

MIN_STORIES, MIN_AGE_DAYS, SILENT_DAYS, POOR_MIN, UNUSED_DAYS = 6, 7, 28, 8, 21
TRIAL_DAYS = 21          # a follow the triage tool created is dropped after this long unless a story about it proved useful
GOOD_SHARE, AVG_MARGIN = 0.25, 0.3
DAY = 86400

db_schema = """CREATE TABLE IF NOT EXISTS outcomes (
  kind TEXT NOT NULL, name TEXT NOT NULL, ts INTEGER NOT NULL, since INTEGER, n INTEGER, avg REAL, hi INTEGER, engaged INTEGER,
  verdict TEXT NOT NULL, detail TEXT DEFAULT '', acted INTEGER DEFAULT 0, PRIMARY KEY (kind, name));"""


def ensure(con):
    con.executescript(db_schema)


def follow_term(name):
    """The term discover.accept() followed for this name ('' = it followed nothing)."""
    t = re.sub(r"[^a-z0-9.+\- ]", "", name.lower().split("/")[-1])[:24].strip()
    return "" if len(t) < 2 or t in ("mcp", "agent", "agents", "server", "api", "ai", "llm", "app", "cli", "sdk", "tool", "tools") else t


def verdict_source(n, avg, hi, engaged, age_days, base_avg):
    """-> (verdict, detail). Pure function so the thresholds are testable."""
    if n == 0 and age_days >= SILENT_DAYS:
        return "silent", f"nothing collected in {int(age_days)} days"
    if age_days < MIN_AGE_DAYS or n < MIN_STORIES:
        return "early", f"{n} stories in {int(age_days)} days"
    share = hi / n
    if engaged or share >= GOOD_SHARE or avg >= base_avg + AVG_MARGIN:
        return "good", f"{n} stories, avg {avg:.1f} (hub {base_avg:.1f}), {share:.0%} rated 4-5, {engaged} engaged"
    if n >= POOR_MIN and avg <= base_avg - AVG_MARGIN and hi == 0:
        return "poor", f"{n} stories, avg {avg:.1f} vs hub {base_avg:.1f}, none rated 4-5, none engaged"
    return "ok", f"{n} stories, avg {avg:.1f} (hub {base_avg:.1f}), {share:.0%} rated 4-5"


def accepted_since(con, did_name, feed_name, now):
    """When this accept happened: the click if recorded, else when its first story arrived (older accepts have no click)."""
    r = con.execute("SELECT min(ts) t FROM discover_feedback WHERE action='accept' AND name=?", (did_name,)).fetchone()
    if r and r["t"]:
        return r["t"]
    r = con.execute("SELECT min(fetched) t FROM items WHERE source=?", (feed_name,)).fetchone()
    return r["t"] if r and r["t"] else None


def engaged_count(con, ids):
    """Stories among `ids` that you saved, read, thumbed up or opened, or that an invited reader opened."""
    if not ids:
        return 0
    import signals
    signals.ensure(con)
    q = ",".join("?" * len(ids))
    return con.execute(f"SELECT count(DISTINCT i.id) FROM items i WHERE i.id IN ({q}) AND (i.saved=1 OR i.read=1 OR i.id IN "
                       f"(SELECT item_id FROM feedback WHERE vote>0) OR i.id IN (SELECT item_id FROM clicks WHERE n>0) "
                       f"OR i.id IN (SELECT item_id FROM signals WHERE kind='open'))", ids).fetchone()[0]


def run(con, apply=False, now=None):
    """Record outcomes for every accepted source and follow. Returns a list of (kind, name, verdict, detail, acted)."""
    now = now or int(time.time())
    ensure(con)
    row = con.execute("SELECT v FROM meta WHERE k='rubric_since'").fetchone()
    scale_start = int(float(row[0])) if row else 0
    base = con.execute("SELECT avg(importance) a FROM items WHERE importance>0 AND enriched=2 AND fetched>=?", (scale_start,)).fetchone()["a"] or 2.8
    feeds = {f["url"]: f for f in json.load(open(db.ROOT / "sources.json")).get("feeds", [])}
    tune = {r["name"]: (r["tune"] or "", r["tune_lock"]) for r in con.execute("SELECT name, tune, tune_lock FROM sources")}
    out = []
    for d in con.execute("SELECT name, extra FROM discoveries WHERE kind='source' AND status='accepted'").fetchall():
        feed = feeds.get(d["extra"])
        if not feed:
            continue   # removed since, or a repaired URL: nothing to judge
        name = feed["name"]
        since = accepted_since(con, d["name"], name, now)
        if not since:
            continue
        rows = con.execute("SELECT id, importance FROM items WHERE source=? AND fetched>=? AND enriched=2 AND importance>0", (name, max(since, scale_start))).fetchall()
        ids = [r["id"] for r in rows]
        n, hi = len(rows), sum(r["importance"] >= 4 for r in rows)
        avg = sum(r["importance"] for r in rows) / n if n else 0
        eng = engaged_count(con, ids)
        verdict, detail = verdict_source(n, avg, hi, eng, (now - since) / DAY, base)
        acted = 0
        t, lock = tune.get(name, ("", 0))
        if apply and verdict == "poor" and t != "muted" and not lock and not feed.get("protect"):
            con.execute("UPDATE sources SET tune='muted' WHERE name=?", (name,))
            acted = 1
        elif t == "muted":
            acted = 1 if verdict == "poor" else 0
        _store(con, "source", name, now, since, n, avg, hi, eng, verdict, detail, acted)
        out.append(("source", name, verdict, detail, acted))
    for d in con.execute("SELECT name FROM discoveries WHERE kind IN ('model','agent','obscure','dataset') AND status='accepted'").fetchall():
        term = follow_term(d["name"])
        f = con.execute("SELECT added FROM follows WHERE term=?", (term,)).fetchone() if term else None
        if not f:
            continue
        since = f[0]
        like = f"%{term}%"
        rows = con.execute("SELECT id FROM items WHERE fetched>=? AND (lower(title) LIKE ? OR lower(tags) LIKE ?)", (since, like, like)).fetchall()
        age = (now - since) / DAY
        verdict = "unused" if age >= UNUSED_DAYS and not rows else "active" if rows else "early"
        detail = f"{len(rows)} stories mention '{term}' since you followed it {int(age)} days ago"
        _store(con, "follow", term, now, since, len(rows), 0, 0, 0, verdict, detail, 0)
        out.append(("follow", term, verdict, detail, 0))
    con.commit()
    settle_trials(con, now)      # the follows triage is only trying
    return out


def settle_trials(con, now=None):
    """Settle the follows the triage tool is trying (trial_follows): a story mentioning the term that is rated 4-5 stars on the current scale, or that you
    engaged with, PROMOTES it to a real follow (alerts, ranking); TRIAL_DAYS without that DROPS it. -> [(term, verdict, detail)]."""
    now = now or int(time.time())
    ensure(con)
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='trial_follows'").fetchone():
        return []
    row = con.execute("SELECT v FROM meta WHERE k='rubric_since'").fetchone()
    scale_start = int(float(row[0])) if row else 0
    out = []
    for t in con.execute("SELECT term, since FROM trial_follows").fetchall():
        like = f"%{t['term']}%"
        rows = con.execute("SELECT id, importance, enriched, fetched FROM items WHERE fetched>=? AND (lower(title) LIKE ? OR lower(tags) LIKE ?)", (t["since"], like, like)).fetchall()
        big = [r for r in rows if r["enriched"] == 2 and (r["importance"] or 0) >= 4 and r["fetched"] >= scale_start]
        engaged = engaged_count(con, [r["id"] for r in rows])
        age = (now - t["since"]) / DAY
        if big or engaged:
            con.execute("INSERT OR IGNORE INTO follows VALUES(?,?)", (t["term"], now))
            con.execute("DELETE FROM trial_follows WHERE term=?", (t["term"],))
            verdict, detail = "promoted", f"{len(big)} big and {engaged} engaged stories mention it: now a real follow"
        elif age >= TRIAL_DAYS:
            con.execute("DELETE FROM trial_follows WHERE term=?", (t["term"],))
            verdict, detail = "dropped", f"no story worth your attention mentioned it in {int(age)} days ({len(rows)} mentions)"
        else:
            verdict, detail = "trial", f"{len(rows)} mentions so far, day {int(age)} of {TRIAL_DAYS}"
        _store(con, "trial", t["term"], now, t["since"], len(rows), 0, len(big), engaged, verdict, detail, 0)
        out.append((t["term"], verdict, detail))
    con.commit()
    return out


def discovery_verdicts(con):
    """{accepted discovery id: 'good' | 'bad' | 'pending'} from how each turned out (sources: outcome verdict; follows: promoted/dropped/active/unused)."""
    ensure(con)
    labels_ = labels(con)                                      # source discoveries with a clear verdict
    rows = {(r["kind"], r["name"]): r["verdict"] for r in con.execute("SELECT kind, name, verdict FROM outcomes")}
    out = {}
    for d in con.execute("SELECT id, kind, name FROM discoveries WHERE status='accepted'"):
        if d["kind"] == "source":
            out[d["id"]] = {"keep": "good", "drop": "bad"}.get(labels_.get(d["id"]), "pending")
        else:
            term = follow_term(d["name"])
            v = rows.get(("trial", term)) or rows.get(("follow", term))
            out[d["id"]] = "good" if v in ("promoted", "active") else "bad" if v in ("dropped", "unused") else "pending"
    return out


def _store(con, kind, name, now, since, n, avg, hi, eng, verdict, detail, acted):
    con.execute("INSERT OR REPLACE INTO outcomes VALUES(?,?,?,?,?,?,?,?,?,?,?)", (kind, name, now, since, n, avg, hi, eng, verdict, detail, acted))


def summary(con):
    """-> {verdict: count} for sources, plus lines for the ones worth telling the owner about."""
    ensure(con)
    rows = con.execute("SELECT kind, name, verdict, detail, acted FROM outcomes").fetchall()
    counts = {}
    for r in rows:
        if r["kind"] == "source":
            counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    notable = [f"{r['name']}: {r['verdict']} ({r['detail']})" for r in rows if r["verdict"] in ("poor", "silent", "unused")]
    return counts, notable


def labels(con):
    """Outcome-derived keep/drop labels for triage's hold-out set: {discovery id: 'keep'|'drop'}. Only clear verdicts."""
    ensure(con)
    feeds = {f["name"]: f["url"] for f in json.load(open(db.ROOT / "sources.json")).get("feeds", [])}
    verdicts = {r["name"]: r["verdict"] for r in con.execute("SELECT name, verdict FROM outcomes WHERE kind='source'")}
    out = {}
    for d in con.execute("SELECT id, extra FROM discoveries WHERE kind='source' AND status='accepted'"):
        name = next((n for n, u in feeds.items() if u == d["extra"]), None)
        v = verdicts.get(name)
        if v == "good":
            out[d["id"]] = "keep"
        elif v in ("poor", "silent"):
            out[d["id"]] = "drop"
    return out


def main():
    apply = "--apply" in sys.argv
    con = db.connect()
    res = run(con, apply=apply)
    for kind, name, v, detail, acted in res:
        print(f"{kind:6} {name[:40]:40} {v:7} {detail}{'  [muted]' if acted and apply else ''}")
    if not res:
        print("nothing accepted yet to judge")


if __name__ == "__main__":
    main()
