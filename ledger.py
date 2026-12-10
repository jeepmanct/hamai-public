#!/usr/bin/env python3
"""The change ledger: every change the app makes to itself, and whether it helped.

  ledger.py            print the ledger and settle anything that is due

record() is called where a change happens (a cost variant adopted, a threshold moved, a patch applied, a prompt adopted, a source retired). It stores the
metrics as they are right now. After SETTLE_DAYS (7; 14 for thresholds, which move slowly) settle() reads the same metrics again and gives a verdict:
  better  the primary metric improved by more than its tolerance, nothing else got worse
  worse   the primary metric, or a guard metric, got worse by more than its tolerance
  same    nothing moved beyond the tolerance (the usual case: most changes are about cost or tidiness, not quality)
A 'worse' change is undone automatically when it is one of the kinds that can be undone safely (cost variant, tuned threshold, a patch the maintainer applied by
itself); anything else is flagged in the Self tab and the weekly report for you to decide. Entries with no metric are recorded as 'info'.
"""
import json
import sys
import time

import db

SCHEMA = """CREATE TABLE IF NOT EXISTS ledger (id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, kind TEXT NOT NULL, ref TEXT NOT NULL, summary TEXT NOT NULL,
  primary_metric TEXT, guards TEXT DEFAULT '[]', before TEXT NOT NULL DEFAULT '{}', after TEXT, verdict TEXT NOT NULL DEFAULT 'pending', settled INTEGER, reverted INTEGER DEFAULT 0,
  auto INTEGER DEFAULT 0)"""
SETTLE_DAYS = {"threshold": 14}
DEFAULT_SETTLE = 7
# metric -> (better direction, tolerance, absolute or relative)
TOL = {"scorer_miss": ("down", 0.10, "abs"), "taste_auc": ("up", 0.04, "abs"), "open_rate": ("up", 0.08, "abs"), "read_rate": ("up", 0.10, "abs"),
       "cost_per_story": ("down", 0.15, "rel"), "selftest_failed": ("down", 0.0, "abs"), "job_failing": ("down", 0.0, "abs"),
       "grouped_share": ("up", 0.03, "abs"), "push_engage": ("up", 0.10, "abs")}
INFO_KINDS = ("retire",)


def ensure(con):
    con.execute(SCHEMA)


def metrics(con, now=None):
    """{name: value or None} for every metric the ledger can track."""
    now = now or time.time()
    out = {k: None for k in TOL}
    try:
        import learning
        for k, v in (learning.metrics(con, int(now)) or {}).items():
            if k in out and isinstance(v, dict):
                out[k] = v.get("value")
    except Exception:
        pass
    try:
        since = int(now) - 14 * 86400
        spent = con.execute("SELECT COALESCE(sum(cost_usd),0) FROM usage WHERE ts>=? AND purpose LIKE 'enrich%'", (since,)).fetchone()[0]
        n = con.execute("SELECT count(*) FROM items WHERE fetched>=? AND enriched=2", (since,)).fetchone()[0]
        out["cost_per_story"] = spent / n if n >= 100 else None
    except Exception:
        pass
    try:
        r = con.execute("SELECT v FROM meta WHERE k='selftest'").fetchone()
        out["selftest_failed"] = len(json.loads(r[0]).get("failed", [])) if r else None
        out["job_failing"] = con.execute("SELECT count(*) FROM jobs WHERE fails>0").fetchone()[0]
    except Exception:
        pass
    try:
        since = int(now) - 7 * 86400
        tot = con.execute("SELECT count(*) FROM items WHERE published>=? AND enriched=2", (since,)).fetchone()[0]
        grp = con.execute("SELECT count(*) FROM items WHERE published>=? AND enriched=2 AND group_id IS NOT NULL AND group_id!=id", (since,)).fetchone()[0]
        out["grouped_share"] = grp / tot if tot >= 200 else None
    except Exception:
        pass
    try:
        out["push_engage"] = push_engagement(con, now)
    except Exception:
        pass
    return out


def pushed_ids(con, now=None, days=14):
    """Item ids of stories that were really pushed (notif_log kind 'story'; items.alerted also marks stories only baselined as already seen, so it cannot be used)."""
    now = int(now or time.time())
    titles = {r[0] for r in con.execute("SELECT title FROM notif_log WHERE kind='story' AND ts>=?", (now - days * 86400,)) if r[0]}
    if not titles:
        return []
    out = []
    for r in con.execute("SELECT id, title FROM items WHERE published>=? AND (group_id IS NULL OR group_id=id)", (now - (days + 3) * 86400,)):
        if r["title"] in titles:
            out.append(r["id"])
    return out


def push_engagement(con, now=None, days=14):
    """Of the stories pushed as alerts in the last `days` days, the share you then opened, saved or voted on. None under 15 pushes."""
    now = int(now or time.time())
    rows = pushed_ids(con, now, days)
    if len(rows) < 15:
        return None
    q = ",".join("?" * len(rows))
    hit = {r[0] for r in con.execute(f"SELECT item_id FROM signals WHERE kind IN ('open','dwell') AND item_id IN ({q})", rows)}
    hit |= {r[0] for r in con.execute(f"SELECT item_id FROM feedback WHERE item_id IN ({q})", rows)}
    hit |= {r[0] for r in con.execute(f"SELECT id FROM items WHERE saved=1 AND id IN ({q})", rows)}
    return len(hit) / len(rows)


def record(con, kind, ref, summary, primary=None, guards=("selftest_failed", "job_failing"), auto=False, now=None):
    """Note a change and snapshot the metrics. Never raises: a ledger problem must not stop the change it describes."""
    try:
        ensure(con)
        con.execute("INSERT INTO ledger(ts,kind,ref,summary,primary_metric,guards,before,auto,verdict) VALUES(?,?,?,?,?,?,?,?,?)",
                    (int(now or time.time()), kind, ref, summary[:300], primary, json.dumps(list(guards)), json.dumps(metrics(con, now)), 1 if auto else 0,
                     "info" if kind in INFO_KINDS else "pending"))
        con.commit()
    except Exception as ex:
        print(f"ledger: could not record {kind} {ref}: {ex}", file=sys.stderr)


def moved(name, before, after):
    """'better' | 'worse' | 'same' for one metric, or None when either value is missing."""
    if before is None or after is None or name not in TOL:
        return None
    direction, tol, mode = TOL[name]
    delta = (after - before) if direction == "up" else (before - after)          # > 0 = improved
    limit = tol * abs(before) if mode == "rel" else tol
    if delta > limit and delta > 0:
        return "better"
    if delta < -limit and delta < 0:
        return "worse"
    return "same"


def judge(entry, now_metrics):
    before = json.loads(entry["before"] or "{}")
    p = entry["primary_metric"]
    why, verdict = [], "same"
    for g in json.loads(entry["guards"] or "[]") + ([p] if p else []):
        m = moved(g, before.get(g), now_metrics.get(g))
        if m == "worse":
            return "worse", f"{g} got worse ({before.get(g)} -> {now_metrics.get(g)})"
    m = moved(p, before.get(p), now_metrics.get(p)) if p else None
    if m == "better":
        verdict = "better"
        why.append(f"{p} improved ({round(before[p], 3)} -> {round(now_metrics[p], 3)})")
    elif m is None and p:
        return "pending", f"waiting for enough data on {p}"
    return verdict, "; ".join(why) or "nothing moved beyond the noise"


def revert(con, e):
    """Undo one 'worse' entry if its kind can be undone safely. -> note or ''."""
    kind, ref = e["kind"], e["ref"]
    if kind == "cost":
        import costcheck
        feature = ref.split(":")[0]
        costcheck.adopt(con, feature, costcheck.BASELINE[feature], why="ledger: change made things worse")
        return f"cost variant for {feature} went back to its default"
    if kind == "threshold":
        import tuner
        name, _, old = ref.partition(":")
        return tuner.revert(con, name, float(old) if old else None)
    if kind == "patch" and e["auto"]:
        import maintainer
        out = maintainer.rollback_proposal(ref)
        return f"patch {ref}: {out.get('status')}"
    return ""


def settle(con, now=None):
    """Judge every entry that is due. -> list of notes."""
    ensure(con)
    now = int(now or time.time())
    cur = metrics(con, now)
    notes = []
    for e in con.execute("SELECT * FROM ledger WHERE verdict='pending' ORDER BY id").fetchall():
        if now - e["ts"] < SETTLE_DAYS.get(e["kind"], DEFAULT_SETTLE) * 86400:
            continue
        verdict, why = judge(e, cur)
        if verdict == "pending":
            if now - e["ts"] > 28 * 86400:      # never got enough data: stop waiting
                con.execute("UPDATE ledger SET verdict='same', settled=?, after=? WHERE id=?", (now, json.dumps(cur), e["id"]))
            continue
        did = ""
        if verdict == "worse":
            try:
                did = revert(con, e)
            except Exception as ex:
                did = f"could not undo automatically: {type(ex).__name__}"
        con.execute("UPDATE ledger SET verdict=?, settled=?, after=?, reverted=? WHERE id=?", (verdict, now, json.dumps(cur), 1 if did and "could not" not in did else 0, e["id"]))
        if verdict == "worse":
            notes.append(f"{e['kind']} {e['ref']}: {why}. " + (did or "Left for you to decide in the Self tab."))
    con.commit()
    return notes


def entries(con, days=45, now=None):
    ensure(con)
    now = int(now or time.time())
    out = []
    for r in con.execute("SELECT * FROM ledger WHERE ts>=? ORDER BY id DESC LIMIT 40", (now - days * 86400,)):
        d = {k: r[k] for k in ("id", "ts", "kind", "ref", "summary", "primary_metric", "verdict", "reverted", "auto")}
        if r["verdict"] in ("better", "worse") and r["after"]:
            d["note"] = judge(r, json.loads(r["after"]))[1]
        out.append(d)
    return out


def summary(con, now=None):
    es = entries(con, 30, now)
    return {"total": len(es), "better": sum(e["verdict"] == "better" for e in es), "worse": sum(e["verdict"] == "worse" for e in es),
            "reverted": sum(1 for e in es if e["reverted"]), "pending": sum(e["verdict"] == "pending" for e in es)}


def main():
    con = db.connect()
    for n in settle(con):
        print(n)
    for e in entries(con):
        print(f"{time.strftime('%m-%d', time.localtime(e['ts']))} {e['kind']:9} {e['verdict']:8} {e['summary'][:90]}")


if __name__ == "__main__":
    main()
