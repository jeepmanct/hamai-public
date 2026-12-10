#!/usr/bin/env python3
"""Active labelling: ask you to rate the stories that teach the scorer the most, instead of a random sample.

  activelabel.py [--n 10]     show what would be asked next (nothing is written)

Every recent story has a meaning vector (embeddings table). For each unrated story we look at the stories you HAVE rated that are nearest in meaning
and ask three questions:
  disagreement  the scorer's stars vs the similarity-weighted stars you gave its neighbours (a big gap = the scorer probably misreads this kind of story)
  novelty       how far the story is from anything you have rated (a topic the answer key has not covered yet)
  thin spot     the story's category has fewer ratings than most
The top stories (spread out, so five copies of one event are not all asked) are added to the answer key as `pick='active'` and served first in the
Rate tab, the daily session and the digest prompt. Scorer stars are never shown to you, as before.

Active picks are deliberately HARD cases, so they are left out of the plain agreement numbers (gold.stats / learning.py scorer_miss), which keep describing a
random sample. They still count everywhere labels are used for learning (taste model, rubric and prompt gates, which compare variants on the same stories).
stats() shows whether this is paying off: how often your rating differs from the scorer by 2+ stars for active picks vs random ones.
"""
import sys
import time

import numpy as np

import db
import gold
import taste

MIN_LABELS = 30        # need this many rated stories with vectors before neighbours mean anything
K, DAYS = 5, 7
DIVERSE_COS = 0.85     # do not pick two stories this close in meaning
W_DIS, W_NOV, W_THIN = 0.7, 0.3, 0.1


def ensure(con):
    gold.ensure(con)


def _unit(v):
    return v / (np.linalg.norm(v) or 1.0)


def labelled(con):
    """{item_id: stars 1-5} from your own answer key (not-ham counts as 1), only those with a vector."""
    ensure(con)
    lab = {}
    for r in con.execute("SELECT item_id, score FROM gold WHERE score IS NOT NULL AND score!=0 AND COALESCE(src,'')!='viewers'"):
        lab[r["item_id"]] = 1 if r["score"] == -1 else r["score"]
    vec = taste.load_vectors(con, lab)
    return {i: s for i, s in lab.items() if i in vec}, vec


def candidates(con, days=DAYS, now=None):
    """[{id, importance, knn, disagreement, novelty, thin, score}] best first; [] until MIN_LABELS ratings exist."""
    ensure(con)
    now = now or int(time.time())
    lab, lvec = labelled(con)
    if len(lab) < MIN_LABELS:
        return []
    ids = list(lab)
    L = np.stack([_unit(lvec[i]) for i in ids])
    stars = np.array([lab[i] for i in ids], dtype=np.float64)
    cats = {}
    for r in con.execute(f"SELECT category c, count(*) n FROM items WHERE id IN ({','.join('?' * len(ids))}) GROUP BY category", ids):
        cats[r["c"] or "other"] = r["n"]
    typical = float(np.median(list(cats.values()))) if cats else 0.0
    rows = con.execute(
        "SELECT id, importance, category, group_id FROM items WHERE enriched=2 AND importance>0 AND published>? AND (group_id IS NULL OR group_id=id) "
        "AND kind!='added' AND id NOT IN (SELECT item_id FROM gold) AND COALESCE(group_id, id) NOT IN "
        "(SELECT COALESCE(group_id, id) FROM items WHERE id IN (SELECT item_id FROM gold))", (now - days * 86400,)).fetchall()
    cvec = taste.load_vectors(con, [r["id"] for r in rows])
    out = []
    for r in rows:
        if r["id"] not in cvec:
            continue
        v = _unit(cvec[r["id"]])
        sims = L @ v
        top = np.argsort(-sims)[:K]
        w = np.maximum(sims[top], 0.0) ** 3 + 1e-9
        knn = float((w * stars[top]).sum() / w.sum())
        dis = abs(r["importance"] - knn)
        nov = float(np.clip((0.80 - float(sims.max())) / 0.3, 0.0, 1.0))
        thin = 1.0 if cats.get(r["category"] or "other", 0) < typical else 0.0
        out.append({"id": r["id"], "importance": r["importance"], "knn": round(knn, 2), "disagreement": round(dis, 2), "novelty": round(nov, 2), "thin": thin,
                    "score": W_DIS * min(dis / 3.0, 1.0) + W_NOV * nov + W_THIN * thin, "_v": v})
    out.sort(key=lambda d: -d["score"])
    return out


def pick(con, n, days=DAYS, now=None):
    """The n most informative stories, spread out in meaning."""
    chosen = []
    for c in candidates(con, days, now):
        if len(chosen) >= n or c["score"] <= 0.05:
            break
        if all(float(c["_v"] @ d["_v"]) < DIVERSE_COS for d in chosen):
            chosen.append(c)
    for c in chosen:
        c.pop("_v", None)
    return chosen


def pending_active(con):
    ensure(con)
    return [r[0] for r in con.execute("SELECT item_id FROM gold WHERE score IS NULL AND pick='active' ORDER BY item_id")]


def top_up(con, n, now=None):
    """Make sure at least n unrated active picks are waiting in the answer key. Returns how many were added (0 if not enough labels yet)."""
    ensure(con)
    have = len(pending_active(con))
    if have >= n:
        return 0
    added = 0
    ts = int(now or time.time())
    for c in pick(con, n - have, now=now):
        con.execute("INSERT OR IGNORE INTO gold(item_id, score, ts, haiku, pick) VALUES(?,NULL,?,?,'active')", (c["id"], ts, c["importance"]))
        added += 1
    con.commit()
    return added


def stats(con):
    """Is it paying off? Rated active picks vs random ones: how often you and the scorer differ by 2+ stars (higher for active = it finds the scorer's blind spots)."""
    ensure(con)
    out = {}
    for name, cond in (("active", "g.pick='active'"), ("random", "g.pick IS NULL")):
        rows = con.execute("SELECT g.score mine, g.haiku FROM gold g WHERE g.score>=1 AND COALESCE(g.src,'')!='viewers' AND " + cond).fetchall()
        miss2 = sum(abs(r["mine"] - r["haiku"]) >= 2 for r in rows)
        out[name] = {"n": len(rows), "big_miss": miss2, "rate": round(miss2 / len(rows), 2) if rows else None}
    out["waiting"] = len(pending_active(con))
    out["ready"] = len(labelled(con)[0]) >= MIN_LABELS
    return out


def main():
    n = int(sys.argv[sys.argv.index("--n") + 1]) if "--n" in sys.argv else 10
    con = db.connect()
    got = pick(con, n)
    if not got:
        print(f"not enough ratings with vectors yet (need {MIN_LABELS}) or nothing to ask")
    for c in got:
        t = con.execute("SELECT title, category FROM items WHERE id=?", (c["id"],)).fetchone()
        print(f"{c['score']:.2f}  scorer {c['importance']} vs neighbours {c['knn']}  novelty {c['novelty']}  [{t['category']}] {t['title'][:80]}")
    print(stats(con))


if __name__ == "__main__":
    main()
