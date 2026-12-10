#!/usr/bin/env python3
"""Link follow-up stories into developing-story threads across days.

  threads.py [--show]    cron: every 3 hours after dedupe
Two stories join a thread when they are 0.2-10 days apart and (a) their meaning vectors are close (cosine >= EMB_LINK) AND the headlines also share
specific words or a specific tag, or the vectors are very close (>= EMB_STRONG) and they share something; stories with no vector fall back to the older
word/tag rule alone. Links join strongest first and a thread never grows past THREAD_MAX stories, so one long-running saga is split into readable chunks
instead of one chain that also swallows unrelated stories. Same-news duplicates are already groups (dedupe.py): threads are built from group heads and every
group member carries its head's thread_id, so counts and timelines show events, not copies.
"""
import json
import re
import sys
import time

import db

EMB_LINK, EMB_STRONG, THREAD_MAX, DAYS = 0.80, 0.88, 20, 14

STOP = set("the a an and or of to in on for with from by at as is are was be new how why what who this that it its into over "
           "after about up out more can will says say said use using now just not you your our their has have had than then "
           "ham amateur radio introducing announcing announces announced welcome podcast episode video show launch launches released release".split())
GENERIC = {"ham-radio", "amateur-radio", "ham", "radio", "news", "tutorial", "opinion", "review", "podcast", "video", "open-source", "software", "firmware"}


def words(title):
    return {w for w in re.findall(r"[a-z0-9][a-z0-9.\-]+", title.lower()) if w not in STOP and len(w) > 2}


def _rule(wa, wb, ta, tb):
    """The older word/tag rule: True when two headlines look like the same developing story."""
    shared = wa & wb
    if not wa or not wb:
        return False
    j = len(shared) / len(wa | wb)
    return (len(shared) >= 2 and j >= 0.25) or bool(shared and ta & tb and j >= 0.2) or j >= 0.5


def build(con, now=None, vectors=None, write=True):
    """Compute threads over the last DAYS days of group heads. -> list of member-id lists (2+ stories each); writes items.thread_id (heads and their group members) when write."""
    now = int(now or time.time())
    since = now - DAYS * 86400
    rows = con.execute("SELECT id,title,tags,published FROM items WHERE published>=? AND kind!='research' AND (group_id IS NULL OR group_id=id)", (since,)).fetchall()
    n = len(rows)
    if vectors is None:
        vectors = {}
        try:
            import numpy as np
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='embeddings'").fetchone():
                ids = [r["id"] for r in rows]
                for k in range(0, len(ids), 500):
                    part = ids[k:k + 500]
                    for iid, blob in con.execute(f"SELECT item_id, vec FROM embeddings WHERE item_id IN ({','.join('?' * len(part))})", part):
                        vectors[iid] = np.frombuffer(blob, dtype=np.float32)
        except Exception as ex:
            print(f"threads: meaning vectors unavailable ({ex}); using headline words only", file=sys.stderr)
            vectors = {}
    freq = {}
    for r in rows:
        for t in set(json.loads(r["tags"] or "[]")):
            freq[t] = freq.get(t, 0) + 1
    common = {t for t, c in freq.items() if c > max(8, 0.06 * n)}
    wsets = [words(r["title"]) for r in rows]
    df = {}
    for ws in wsets:
        for w in ws:
            df[w] = df.get(w, 0) + 1
    chatter = {w for w, c in df.items() if c > max(6, 0.025 * n)}   # words in many unrelated headlines (vendor names, "radar", "week")
    info = [(r["id"], ws - chatter, {t for t in json.loads(r["tags"] or "[]") if t not in GENERIC and t not in common}, r["published"]) for r, ws in zip(rows, wsets)]
    have = [k for k, i in enumerate(info) if i[0] in vectors]
    pairs = []   # (score, a, b) with a, b indexes into info
    if len(have) >= 0.5 * n and have:
        import numpy as np
        M = np.stack([vectors[info[k][0]] for k in have])
        S = M @ M.T
        for x, y in zip(*np.nonzero(np.triu(S >= EMB_LINK, 1))):
            a, b = have[int(x)], have[int(y)]
            ida, wa, ta, pa = info[a]
            idb, wb, tb, pb = info[b]
            gap = abs(pa - pb)
            if gap < 0.2 * 86400 or gap > 10 * 86400:
                continue
            cos = float(S[x, y])
            shares = bool(wa & wb or ta & tb)
            if (_rule(wa, wb, ta, tb) and cos >= EMB_LINK) or (cos >= EMB_STRONG and shares):
                pairs.append((cos, a, b))
        rest = [k for k in range(n) if k not in set(have)]
        for a in rest:   # stories without a vector: the older rule against everything
            for b in range(n):
                if a != b and (b in rest and b < a):
                    continue
                gap = abs(info[a][3] - info[b][3])
                if 0.2 * 86400 <= gap <= 10 * 86400 and _rule(info[a][1], info[b][1], info[a][2], info[b][2]):
                    pairs.append((0.5, min(a, b), max(a, b)))
    else:
        for a in range(n):
            for b in range(a + 1, n):
                gap = abs(info[a][3] - info[b][3])
                if 0.2 * 86400 <= gap <= 10 * 86400 and _rule(info[a][1], info[b][1], info[a][2], info[b][2]):
                    pairs.append((0.5, a, b))
    pairs.sort(reverse=True)
    parent, size = list(range(n)), [1] * n

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for _, a, b in pairs:
        ra, rb = find(a), find(b)
        if ra != rb and size[ra] + size[rb] <= THREAD_MAX:
            parent[rb] = ra
            size[ra] += size[rb]
    comps = {}
    for k, i in enumerate(info):
        comps.setdefault(find(k), []).append(i[0])
    threads = [m for m in comps.values() if len(m) >= 2]
    if write:
        con.execute("UPDATE items SET thread_id=NULL WHERE thread_id IS NOT NULL AND published>=?", (since,))
        for members in threads:
            tid = min(members)
            con.executemany("UPDATE items SET thread_id=? WHERE id=?", [(tid, m) for m in members])
        con.execute("UPDATE items SET thread_id=(SELECT h.thread_id FROM items h WHERE h.id=items.group_id) WHERE group_id IS NOT NULL AND group_id!=id AND published>=?", (since,))
        con.commit()
    return threads


def main():
    con = db.connect()
    threads = build(con)
    n = con.execute("SELECT count(*) FROM items WHERE published>=? AND kind!='research' AND (group_id IS NULL OR group_id=id)", (int(time.time()) - DAYS * 86400,)).fetchone()[0]
    print(f"threads: {len(threads)} developing stories among {n} recent stories (largest {max((len(t) for t in threads), default=0)})")
    if "--show" in sys.argv:
        for members in sorted(threads, key=len, reverse=True)[:6]:
            print("---")
            for r in con.execute(f"SELECT published,title,source FROM items WHERE id IN ({','.join(map(str, members))}) ORDER BY published"):
                print(" ", time.strftime("%m-%d", time.localtime(r["published"])), r["title"][:90], "|", r["source"])


if __name__ == "__main__":
    main()
