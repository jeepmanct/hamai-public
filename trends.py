#!/usr/bin/env python3
"""Trends tab data (no API calls).

landscape(): what the news is about. Per tag: stories in the last 7 days, its share of all stories, and how that share changed versus the 14
days before (percentage points). Using share, not raw counts, keeps new sources from making everything look hot.
"""
import collections
import json
import re
import time

SKIP = {"ham", "ham-radio", "amateur-radio", "radio", "news", "tutorial", "opinion", "how-to-opinion", "general", "other"}


def landscape(con, now=None, limit=45):
    now = now or int(time.time())
    q = "SELECT tags FROM items WHERE published>? AND published<=? AND (group_id IS NULL OR group_id=id)"
    recent = con.execute(q, (now - 7 * 86400, now)).fetchall()
    prior = con.execute(q, (now - 21 * 86400, now - 7 * 86400)).fetchall()
    if len(recent) < 30 or len(prior) < 30:
        return []
    names = {re.sub(r"[^a-z0-9]+", "-", r[0].lower()).strip("-") for r in con.execute("SELECT name FROM sources")}
    c7, c14 = collections.Counter(), collections.Counter()
    for rows, c in ((recent, c7), (prior, c14)):
        for r in rows:
            for t in set(json.loads(r["tags"] or "[]")):
                if t not in SKIP and t not in names and len(t) > 2:
                    c[t] += 1
    out = []
    for t, n7 in c7.items():
        n14 = c14[t]
        if n7 < 3 or n7 + n14 < 6:
            continue
        s7, s14 = 100 * n7 / len(recent), 100 * n14 / len(prior)   # share of all stories that mention the tag, now and before
        out.append({"tag": t, "n": n7, "before": n14, "share": round(s7, 1), "delta": round(s7 - s14, 1)})
    return sorted(out, key=lambda x: -x["n"])[:limit]

