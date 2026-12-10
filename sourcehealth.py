#!/usr/bin/env python3
"""One table for "is each source worth keeping?": delivery, value and cost side by side (Admin > Source health).

  build(con)   -> {'rows': [...], 'summary': {...}}

Pulls together what other modules already measure: fetch status (sources table), volume and star ratings (items), who breaks stories and who copies
(leadtime.py) and the estimated scoring cost (retire.COST_PER_STORY). It only reads; muting and retiring stay with tune_sources.py, leadtime.py and retire.py.
A source gets ONE verdict, the most urgent that applies: retired, failing, silent, stalled, copy-cat, low value, scoop, healthy.
"""
import time

import leadtime
import retire

STALL_MIN_30D = 8        # a feed that gave this many stories in 30 days should not have gone a whole week without one
LOW_N, LOW_SIGNAL = 15, 0.05
ORDER = ("failing", "rate-limited", "stalled", "silent", "copy-cat", "low value", "retired", "healthy", "scoop")


def verdict(r):
    """Pure: one source's numbers -> (key, reason). `r` needs retired, last_error, n7, n30, signal, groups, firsts, lag, scoops."""
    if r["retired"]:
        return "retired", "Not collected any more (muted for weeks with nothing from you)"
    if r["last_error"] and r["last_error"].startswith("rate-limited"):
        return "rate-limited", "The site is limiting how often we can read it; it is retried less often"
    if r["last_error"]:
        return "failing", r["last_error"][:120]
    if r["n30"] == 0:
        return "silent", "Nothing new in 30 days"
    if r["n7"] == 0 and r["n30"] >= STALL_MIN_30D:
        return "stalled", f"{r['n30']} stories in 30 days, none this week"
    if r["groups"] >= leadtime.MIN_GROUPS and r["firsts"] / r["groups"] < leadtime.FIRST_MAX and r["lag"] >= leadtime.LAG_MIN:
        return "copy-cat", f"first on {r['firsts']} of {r['groups']} shared stories, usually {r['lag']:.0f} h late"
    if r["rated"] >= LOW_N and r["signal"] < LOW_SIGNAL:
        return "low value", f"{r['signal']:.0%} of {r['rated']} rated stories were 4-5 stars"
    if r["scoops"] >= leadtime.SCOOP_MIN:
        return "scoop", f"first on {r['scoops']} big stories"
    return "healthy", ""


def build(con, now=None):
    now = now or int(time.time())
    d7, d30 = now - 7 * 86400, now - 30 * 86400
    vol = {r["source"]: r for r in con.execute(
        "SELECT source, count(*) n30, sum(published>=?) n7, sum(enriched=2) rated, sum(enriched=2 AND importance>=4) hi, max(published) newest "
        "FROM items WHERE published>=? AND (group_id IS NULL OR group_id=id) GROUP BY source", (d7, d30))}
    lt = leadtime.compute(con, now)
    rows = []
    for s in con.execute("SELECT * FROM sources ORDER BY name"):
        v, l = vol.get(s["name"]), lt.get(s["name"], {})
        r = {"name": s["name"], "kind": s["kind"] or "", "retired": bool(s["retired"]) if "retired" in s.keys() else False,
             "tune": (s["tune"] or "") if "tune" in s.keys() else "", "last_ok": s["last_ok"] or 0, "last_error": s["last_error"] or "",
             "n7": (v["n7"] or 0) if v else 0, "n30": v["n30"] if v else 0, "rated": (v["rated"] or 0) if v else 0, "hi": (v["hi"] or 0) if v else 0,
             "newest": v["newest"] if v else 0, "groups": l.get("groups", 0), "firsts": l.get("firsts", 0), "lag": round(l.get("lag", 0.0), 1),
             "unique": l.get("unique", 0), "scoops": l.get("scoops", 0)}
        r["signal"] = round(r["hi"] / r["rated"], 2) if r["rated"] else 0.0
        r["cost30"] = round(r["n30"] * retire.COST_PER_STORY, 3)
        r["cost_per_hit"] = round(r["cost30"] / r["hi"], 4) if r["hi"] else None    # dollars of scoring per 4-5 star story
        r["verdict"], r["why"] = verdict(r)
        rows.append(r)
    rows.sort(key=lambda r: (ORDER.index(r["verdict"]), -r["n30"], r["name"]))
    count = {k: 0 for k in ORDER}
    for r in rows:
        count[r["verdict"]] += 1
    return {"rows": rows, "summary": {"total": len(rows), "counts": count, "cost30": round(sum(r["cost30"] for r in rows), 2),
                                      "cost_on_weak": round(sum(r["cost30"] for r in rows if r["verdict"] in ("copy-cat", "low value", "stalled")), 2)}}
