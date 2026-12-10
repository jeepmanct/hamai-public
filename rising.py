#!/usr/bin/env python3
"""'Rising now': names and topics that are suddenly in the news. Compares the last 36 hours with the 15 days before them, after scaling
for how much more (or less) the hub collects now, so adding sources does not make everything look like it is surging.

A term is a tag, or a name with a version number in a headline (FT-710, IC-7300, WSJT-X 2.7). It must appear in at least 3 stories from 3 different
outlets (not counting an outlet named after the term itself), at least 2x the expected rate. No API calls.
"""
import collections
import json
import re
import time

GENERIC = set("ham-radio amateur-radio ham radio news tutorial opinion review podcast video youtube open-source software firmware update "
              "release latest-news hf vhf uhf antenna antennas".split())
NAMED = re.compile(r"\b[A-Z][A-Za-z]*-?[A-Za-z]*[ -]?[0-9][0-9.]*[A-Za-z]*\b")


def terms(row):
    out = {t for t in json.loads(row["tags"] or "[]") if t not in GENERIC and len(t) > 2}
    out |= {m.lower().strip() for m in NAMED.findall(row["title"])}
    return out


def compute(con, now=None, limit=6):
    now = now or int(time.time())
    recent_s, base_s = 36 * 3600, 17 * 86400
    q = "SELECT id,title,tags,source,url,importance FROM items WHERE published>? AND published<=? AND (group_id IS NULL OR group_id=id)"
    recent = con.execute(q, (now - recent_s, now)).fetchall()
    base = con.execute(q, (now - base_s, now - recent_s)).fetchall()
    if len(recent) < 20 or len(base) < 40:
        return []
    rd, bd = recent_s / 86400, (base_s - recent_s) / 86400
    scale = (len(recent) / rd) / (len(base) / bd)
    now_n, now_src, example = collections.Counter(), collections.defaultdict(set), {}
    for r in recent:
        for t in terms(r):
            now_n[t] += 1
            now_src[t].add(r["source"])
            if t not in example or r["importance"] > example[t]["importance"]:
                example[t] = r
    before = collections.Counter(t for r in base for t in terms(r))
    out = []
    for t, n in now_n.items():
        outlets = {s for s in now_src[t] if t.replace("-", " ") not in s.lower().replace("-", " ")}
        if n < 3 or len(outlets) < 3:
            continue
        ratio = (n + 1) / (before[t] / bd * rd * scale + 1)
        if ratio >= 2.0:
            ex = example[t]
            out.append({"term": t, "count": n, "outlets": len(outlets), "ratio": round(ratio, 1),
                        "story": {"id": ex["id"], "title": ex["title"], "url": ex["url"]}})
    return sorted(out, key=lambda x: (-x["ratio"], -x["count"]))[:limit]
