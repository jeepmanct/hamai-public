#!/usr/bin/env python3
"""Format learning: which kinds of story you actually open and finish (news, blog, research, video, community, lab, code, docs).

For each kind, from your reading signals:
  shown   stories of that kind that were on screen
  opened  of those, how many you opened
  read    of those opened, how many you stayed away from the hub for 30 s or more (you read them)
  steps   course steps of that kind you completed / were given
weights() turns that into a multiplier per kind (1.0 = average, 0.5-1.5), shrunk toward average for kinds with little data and absent until
there is enough data overall, so a handful of taps never changes anything. The course planner and the daily session use the weights as a tie-breaker and a hint.
"""
import json

import db
import signals

MIN_SHOWN_TOTAL, PRIOR_SHOWN = 150, 25
READ_SECS = signals.READ_SECS
LO, HI = 0.5, 1.5


def stats(con):
    signals.ensure(con)
    by = {}
    row = lambda k: by.setdefault(k, {"kind": k, "shown": 0, "opened": 0, "read": 0, "steps_done": 0, "steps": 0})
    for r in con.execute("SELECT i.kind k, count(DISTINCT s.item_id) n FROM signals s JOIN items i ON i.id=s.item_id WHERE s.kind='shown' GROUP BY i.kind"):
        row(r["k"])["shown"] = r["n"]
    for r in con.execute("SELECT i.kind k, count(DISTINCT s.item_id) n FROM signals s JOIN items i ON i.id=s.item_id WHERE s.kind='open' GROUP BY i.kind"):
        row(r["k"])["opened"] = r["n"]
    for r in con.execute("SELECT i.kind k, count(DISTINCT s.item_id) n FROM signals s JOIN items i ON i.id=s.item_id WHERE s.kind='dwell' AND s.val>=? GROUP BY i.kind", (READ_SECS,)):
        row(r["k"])["read"] = r["n"]
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='courses'").fetchone():
        for c in con.execute("SELECT steps FROM courses"):
            for st in json.loads(c["steps"]):
                if st.get("kind") != "story":
                    continue
                r = con.execute("SELECT kind FROM items WHERE id=?", (st["id"],)).fetchone()
                if r:
                    d = row(r["kind"])
                    d["steps"] += 1
                    d["steps_done"] += bool(st.get("done"))
    return sorted(by.values(), key=lambda d: -d["shown"])


def weights(con):
    """{kind: multiplier} or {} while there is too little data."""
    st = stats(con)
    shown, opened, read = sum(d["shown"] for d in st), sum(d["opened"] for d in st), sum(d["read"] for d in st)
    if shown < MIN_SHOWN_TOTAL or opened < 5:
        return {}
    g_open, g_read = opened / shown, (read + 1) / (opened + 2)
    base = g_open * g_read
    out = {}
    for d in st:
        o = (d["opened"] + PRIOR_SHOWN * g_open) / (d["shown"] + PRIOR_SHOWN)
        r = (d["read"] + 2 * g_read) / (d["opened"] + 2)
        out[d["kind"]] = round(min(HI, max(LO, (o * r) / base)), 2) if base else 1.0
    return out


def hint(con):
    """One sentence for the course planner, or '' when nothing stands out."""
    w = weights(con)
    up = [k for k, v in sorted(w.items(), key=lambda kv: -kv[1]) if v >= 1.25]
    down = [k for k, v in sorted(w.items(), key=lambda kv: kv[1]) if v <= 0.75]
    parts = []
    if up:
        parts.append("tends to finish " + ", ".join(up) + " pieces")
    if down:
        parts.append("rarely opens " + ", ".join(down) + " pieces")
    return ("This reader " + " and ".join(parts) + ". Prefer the first kind where it is a close call, but never at the cost of a good learning order.") if parts else ""
