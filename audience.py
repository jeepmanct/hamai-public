#!/usr/bin/env python3
"""What do your invited readers open?  Aggregate only: no reader, link or address is ever identified.

Source: the `clicks` table, which holds story opens from share links and subscriber emails (de-duplicated per address and day by share.py) and, since
signals.py keeps your own opens apart, nothing of yours. It stores a story id and a count per day, never who opened it, so this module CANNOT tell readers apart
and nothing here is personal: with a handful of invited readers a per-person profile would be both statistically empty and a privacy cost nobody agreed to.

  interest(con)   for each category and tag: opens, distinct stories opened, and lift = (its share of all reader opens) / (its share of stories published).
                  A topic is listed only with MIN_OPENS opens across MIN_STORIES different stories, so one curious click is never a trend.
Used by the Learning tab (owner only) and, via `clicks`, as evidence in outcomes.py that a source's stories get read. It does not change what any reader is shown.
"""
import json
import time

MIN_OPENS, MIN_STORIES, TOP = 5, 3, 8


def interest(con, days=30, now=None):
    """{'opens': n, 'stories': n, 'categories': [...], 'tags': [...]} with lift per topic; empty lists while the signal is too thin."""
    now = now or time.time()
    day0 = time.strftime("%Y-%m-%d", time.localtime(now - days * 86400))
    opened = con.execute("SELECT i.id, i.category, i.tags, sum(c.n) n FROM clicks c JOIN items i ON i.id=c.item_id WHERE c.day>=? GROUP BY i.id", (day0,)).fetchall()
    total_opens = sum(r["n"] for r in opened)
    out = {"opens": total_opens, "stories": len(opened), "categories": [], "tags": []}
    if total_opens < MIN_OPENS:
        return out
    pub = con.execute("SELECT category, tags FROM items WHERE published>=? AND enriched=2", (int(now - days * 86400),)).fetchall()
    n_pub = len(pub) or 1
    base_cat, base_tag = {}, {}
    for r in pub:
        base_cat[r["category"] or "other"] = base_cat.get(r["category"] or "other", 0) + 1
        for t in set(json.loads(r["tags"] or "[]")):
            base_tag[t] = base_tag.get(t, 0) + 1
    cat, tag = {}, {}
    for r in opened:
        c = cat.setdefault(r["category"] or "other", [0, 0])
        c[0] += r["n"]
        c[1] += 1
        for t in set(json.loads(r["tags"] or "[]")):
            g = tag.setdefault(t, [0, 0])
            g[0] += r["n"]
            g[1] += 1

    def rows(agg, base):
        res = [{"name": k, "opens": o, "stories": s, "lift": round((o / total_opens) / (max(base.get(k, 0), 1) / n_pub), 2)}
               for k, (o, s) in agg.items() if o >= MIN_OPENS and s >= MIN_STORIES]
        return sorted(res, key=lambda x: (-x["opens"], -x["lift"]))[:TOP]
    out["categories"], out["tags"] = rows(cat, base_cat), rows(tag, base_tag)
    return out
