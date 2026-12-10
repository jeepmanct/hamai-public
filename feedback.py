#!/usr/bin/env python3
"""Taste signal from your thumbs (+1 / -1) and saves (+1). Feeds rank.py, which stores the result in items.fb
(used for sorting only; the star rating on a card never goes down because of taste).

For each source and each tag: affinity = (ups - downs) / (ups + downs + 3), so one vote barely moves anything and
a consistent habit approaches +-1. A story's adjustment = 0.7 * its source's affinity + 0.3 * the mean affinity of its
tags that have any votes, then your own thumb on that very story adds +-1; the total is limited to +-1.5.
Opening a story and staying away from the hub for 30 s+ (signals.py) counts as a thumbs-up when you gave no vote.
Nothing is applied until you have at least MIN_VOTES votes/saves, so a few early taps cannot warp the feed.
"""
import json
import time

MIN_VOTES = 6
LOOKBACK_DAYS = 120


def set_vote(con, item_id, vote):
    vote = max(-1, min(1, int(vote)))
    if not con.execute("SELECT 1 FROM items WHERE id=?", (item_id,)).fetchone():
        raise ValueError("no such story")
    if vote:
        con.execute("INSERT OR REPLACE INTO feedback VALUES(?,?,?)", (item_id, vote, int(time.time())))
    else:
        con.execute("DELETE FROM feedback WHERE item_id=?", (item_id,))
    con.commit()
    return vote


def _signals(con, now):
    """(item_id, vote, source, tags) for every vote and every saved story in the lookback window."""
    cut = now - LOOKBACK_DAYS * 86400
    out = {}
    for r in con.execute("SELECT id, source, tags, vote FROM items JOIN feedback ON item_id=id WHERE published>=?", (cut,)):
        out[r["id"]] = (r["vote"], r["source"], json.loads(r["tags"] or "[]"))
    for r in con.execute("SELECT id, source, tags FROM items WHERE saved=1 AND published>=?", (cut,)):
        out.setdefault(r["id"], (1, r["source"], json.loads(r["tags"] or "[]")))   # a thumb-down on a saved story still wins
    try:   # opened and read for 30 s+ counts as a quiet thumbs-up, but never over an explicit vote or save
        import signals
        for i in signals.read_ids(con, cut):
            r = con.execute("SELECT source, tags FROM items WHERE id=? AND published>=?", (i, cut)).fetchone()
            if r:
                out.setdefault(i, (1, r["source"], json.loads(r["tags"] or "[]")))
    except Exception:
        pass
    return list(out.values())


def affinities(con, now=None):
    now = now or int(time.time())
    sig = _signals(con, now)
    if len(sig) < MIN_VOTES:
        return {}, {}
    ups, downs = {}, {}
    for vote, source, tags in sig:
        for key in [("s", source)] + [("t", t) for t in tags]:
            (ups if vote > 0 else downs)[key] = (ups if vote > 0 else downs).get(key, 0) + 1
    return {k: (ups.get(k, 0) - downs.get(k, 0)) / (ups.get(k, 0) + downs.get(k, 0) + 3) for k in set(ups) | set(downs)}, \
           {k: ups.get(k, 0) + downs.get(k, 0) for k in set(ups) | set(downs)}


def boosts(con, since, now=None):
    """{item_id: (adjustment, reason)} for stories published since `since` (only non-zero ones)."""
    aff, _n = affinities(con, now)
    if not aff:
        return {}
    own = {r["item_id"]: r["vote"] for r in con.execute("SELECT item_id, vote FROM feedback")}
    out = {}
    for r in con.execute("SELECT id, source, tags FROM items WHERE published>=? AND enriched=2", (since,)):
        sa = aff.get(("s", r["source"]), 0.0)
        ta = [aff[("t", t)] for t in json.loads(r["tags"] or "[]") if ("t", t) in aff]
        b = 0.7 * sa + (0.3 * sum(ta) / len(ta) if ta else 0.0)
        b += own.get(r["id"], 0)
        b = max(-1.5, min(1.5, b))
        if abs(b) >= 0.05:
            why = ("you like" if b > 0 else "you often skip") + f" {r['source']}" if abs(sa) >= 0.15 else \
                  ("matches topics you like" if b > 0 else "matches topics you skip")
            if r["id"] in own:
                why = "your " + ("thumbs-up" if own[r["id"]] > 0 else "thumbs-down")
            out[r["id"]] = (round(b, 2), why)
    return out
