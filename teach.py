#!/usr/bin/env python3
"""Smarter rating requests: instead of random stories, put the ones the tool is least sure about in front of you in the Rate stories tab.

  teach.py [--dry]     daily from enrich.py's daily hook

Each day, if fewer than MAX_PENDING stories are waiting to be rated, up to PER_DAY more are added to the answer key (gold table, shown WITHOUT the
scorer's score). Candidates are recent stories you have not rated, voted on or saved, ranked by how much your answer would teach the tool:
  +3    the recall audit found the wider world treated it as big but the scorer gave it 1-2 stars (a likely taste miss)
  +0..2 your taste model and the scorer disagree (it thinks you would like a story the scorer rated low, or the reverse)
  +1    a 3-star story (the boundary where alerts and the scorer's rubric are most sensitive)
  +0..1 a small deterministic shuffle so ties do not always pick the same kinds of stories
At most one story per duplicate group and at most MAX_PER_CATEGORY per category per day, so a day's picks are varied.
"""
import hashlib
import sys
import time

import db

PER_DAY, MAX_PENDING, MAX_PER_CATEGORY, WINDOW_DAYS = 6, 18, 2, 7


def jitter(item_id, day):
    return int(hashlib.sha1(f"{day}:{item_id}".encode()).hexdigest()[:6], 16) / 0xFFFFFF


def candidates(con, now=None):
    now = now or int(time.time())
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    rows = [dict(r) for r in con.execute(
        "SELECT id, importance, category, COALESCE(group_id, id) grp FROM items WHERE enriched=2 AND importance>0 AND published>? AND kind!='added' "
        "AND id NOT IN (SELECT item_id FROM gold) AND COALESCE(group_id, id) NOT IN (SELECT COALESCE(group_id, id) FROM items WHERE id IN (SELECT item_id FROM gold)) "
        "AND saved=0 AND id NOT IN (SELECT item_id FROM feedback)", (now - WINDOW_DAYS * 86400,))]
    low = set()
    try:
        low = {r["item_id"] for r in con.execute("SELECT item_id FROM recall_audit WHERE status='low' AND item_id IS NOT NULL")}
    except Exception:
        pass
    pred = {}
    try:
        import taste
        pred = taste.predict(con, [r["id"] for r in rows])
    except Exception:
        pass
    act = {}
    try:   # scorer vs the answer key's nearest neighbours, novelty, thin categories (activelabel.py); empty until enough ratings have vectors
        import activelabel
        act = {c["id"]: c["score"] for c in activelabel.candidates(con, WINDOW_DAYS, now)}
    except Exception:
        pass
    for r in rows:
        s = jitter(r["id"], day) + 2.5 * act.get(r["id"], 0.0)
        if r["id"] in low:
            s += 3
        p = pred.get(r["id"])
        if p is not None:
            expected = 1 + 4 * p                                     # what the taste model would score it, on the 1-5 scale
            s += min(2.0, abs(expected - r["importance"]) / 2)
        if r["importance"] == 3:
            s += 1
        r["score"] = s
    return sorted(rows, key=lambda r: -r["score"])


def run(con, dry=False, now=None):
    """Add today's teaching picks to the answer key. Returns the number added."""
    now = now or int(time.time())
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    import gold
    gold.ensure(con)
    if (con.execute("SELECT v FROM meta WHERE k='teach-day'").fetchone() or [""])[0] == day and not dry:
        return 0
    pending = con.execute("SELECT count(*) FROM gold WHERE score IS NULL AND pick='active'").fetchone()[0]   # the older random backlog must not block the chosen questions
    room = min(PER_DAY, MAX_PENDING - pending)
    if room <= 0:
        return 0
    picked, groups, cats, pvec = [], set(), {}, []
    cand = candidates(con, now)
    try:
        import taste
        vecs = taste.load_vectors(con, [r["id"] for r in cand[:150]])
    except Exception:
        vecs = {}
    for r in cand:
        if r["grp"] in groups or cats.get(r["category"] or "other", 0) >= MAX_PER_CATEGORY:
            continue
        v = vecs.get(r["id"])
        if v is not None:
            u = v / (float((v ** 2).sum()) ** 0.5 or 1.0)
            if any(float(u @ w) >= 0.85 for w in pvec):     # three stories about one event teach the same thing
                continue
            pvec.append(u)
        picked.append(r)
        groups.add(r["grp"])
        cats[r["category"] or "other"] = cats.get(r["category"] or "other", 0) + 1
        if len(picked) >= room:
            break
    if not dry:
        for r in picked:
            con.execute("INSERT OR IGNORE INTO gold(item_id, score, ts, haiku, pick) VALUES(?,NULL,?,?,'active')", (r["id"], now, r["importance"]))
        con.execute("INSERT OR REPLACE INTO meta VALUES('teach-day', ?)", (day,))
        con.commit()
    return len(picked)


def main():
    dry = "--dry" in sys.argv
    n = run(db.connect(), dry=dry)
    print(("DRY RUN: would add " if dry else "added ") + f"{n} stories to the rating queue")


if __name__ == "__main__":
    main()
