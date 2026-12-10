#!/usr/bin/env python3
"""Hand-labelled answer key for the story scorer.

  Rate stories tab -> a fixed sample of ~50 recent stories, shown WITHOUT the model's score so it can't anchor you.
  You give each a 1-5 (same scale the scorer uses), "not about ham radio", or skip. stats() then compares your labels with
  what the scorer said (exact / within one star / bias / by snippet length), so prompt or input changes can be measured.

  gold.py            print the current agreement report
  scoreeval.py       re-score the labelled stories with other inputs and compare against the same labels
"""
import random
import time

import db

SAMPLE_QUOTA = {1: 10, 2: 15, 3: 15, 4: 10}   # tier -> count; tier 4 means a stored score of 4 or 5 (rare, so oversampled)
NOT_AI, SKIP = -1, 0
THIN = 200                                    # snippet shorter than this = "thin input" (matches enrich.py)


def ensure(con):
    con.executescript("CREATE TABLE IF NOT EXISTS gold (item_id INTEGER PRIMARY KEY, score INTEGER, ts INTEGER, haiku INTEGER NOT NULL);")
    if "src" not in [r[1] for r in con.execute("PRAGMA table_info(gold)")]:
        con.execute("ALTER TABLE gold ADD COLUMN src TEXT")   # NULL = rated by you; 'viewers' = pooled from share-link viewers (see pool_viewers)
        con.commit()
    if "pick" not in [r[1] for r in con.execute("PRAGMA table_info(gold)")]:
        con.execute("ALTER TABLE gold ADD COLUMN pick TEXT")  # NULL = random sample; 'active' = chosen because the scorer is likely wrong (activelabel.py): hard cases, left out of stats()
        con.commit()


def build(con, days=14, seed=42):
    """Pick the sample once and keep it (the scorer's score is frozen alongside, so later re-scoring can't move the goalposts)."""
    ensure(con)
    if con.execute("SELECT count(*) FROM gold").fetchone()[0]:
        return
    rng = random.Random(seed)
    since = int(time.time()) - days * 86400
    now = int(time.time())
    for tier, quota in SAMPLE_QUOTA.items():
        imps = (4, 5) if tier == 4 else (tier,)
        rows = con.execute(
            f"SELECT id, importance FROM items WHERE enriched=2 AND published>? AND importance IN ({','.join('?' * len(imps))}) "
            "AND (group_id IS NULL OR group_id=id) AND kind!='added' ORDER BY id", (since, *imps)).fetchall()
        for r in rng.sample(rows, min(quota, len(rows))):
            con.execute("INSERT OR IGNORE INTO gold(item_id, score, ts, haiku) VALUES(?,NULL,?,?)", (r["id"], now, r["importance"]))
    con.commit()


EXTEND_QUOTA = {1: 12, 2: 16, 3: 14, 4: 8}


def extend(con, n_quota=None, days=14, seed=None):
    """Add another round of stories to rate: new stories only (none already sampled, none from an already-sampled story group), stratified by the
    scorer's score like build(), and spread across categories within each level so thin categories get represented."""
    ensure(con)
    quota = n_quota or EXTEND_QUOTA
    rng = random.Random(seed if seed is not None else int(time.time()))
    since = int(time.time()) - days * 86400
    now = int(time.time())
    used = "SELECT COALESCE(group_id, id) FROM items WHERE id IN (SELECT item_id FROM gold)"
    added = 0
    for tier, want in quota.items():
        imps = (4, 5) if tier == 4 else (tier,)
        rows = con.execute(
            f"SELECT id, importance, category FROM items WHERE enriched=2 AND published>? AND importance IN ({','.join('?' * len(imps))}) "
            f"AND (group_id IS NULL OR group_id=id) AND kind!='added' AND id NOT IN (SELECT item_id FROM gold) "
            f"AND COALESCE(group_id, id) NOT IN ({used})", (since, *imps)).fetchall()
        by = {}
        for r in rows:
            by.setdefault(r["category"] or "other", []).append(r)
        for lst in by.values():
            rng.shuffle(lst)
        cats = sorted(by)
        picked = []
        while len(picked) < want and any(by.values()):
            rng.shuffle(cats)
            for c in cats:           # round-robin over categories
                if by[c] and len(picked) < want:
                    picked.append(by[c].pop())
        for r in picked:
            con.execute("INSERT OR IGNORE INTO gold(item_id, score, ts, haiku) VALUES(?,NULL,?,?)", (r["id"], now, r["importance"]))
            added += 1
    con.commit()
    return added


def items(con):
    """The sample for the UI in a fixed mixed order. The scorer's score is deliberately left out."""
    build(con)
    out = []
    for r in con.execute("SELECT g.item_id, g.score, g.pick, i.title, i.source, i.url, i.published, i.summary, i.snippet, i.kind "
                         "FROM gold g JOIN items i ON i.id=g.item_id WHERE COALESCE(g.pick,'')!='own'"):   # Today ratings stay out of the Rate tab
        out.append({"pick": r["pick"], "id": r["item_id"], "score": r["score"], "title": r["title"], "source": r["source"], "url": r["url"],
                    "published": r["published"], "kind": r["kind"], "summary": r["summary"] or "",
                    "snippet": (r["snippet"] or "")[:400] + ("…" if len(r["snippet"] or "") > 400 else "")})
    out.sort(key=lambda x: (x["pick"] != "active", (x["id"] * 2654435761) % 1000003))     # active picks first, otherwise mixed so the next story isn't predictable
    return out


def set_label(con, item_id, score):
    ensure(con)
    score = int(score)
    if score not in (NOT_AI, SKIP, 1, 2, 3, 4, 5):
        raise ValueError("score must be 1-5, 0 (skip) or -1 (not about ham radio)")
    cur = con.execute("UPDATE gold SET score=?, ts=? WHERE item_id=?", (score, int(time.time()), int(item_id)))
    if not cur.rowcount:
        raise ValueError("not in the sample")
    con.commit()


def rate_story(con, item_id, score):
    """Your rating for any story (e.g. from the Today page). Stories outside the sample join the answer key as pick='own': like active picks
    they are not a random sample (you chose them), so stats() leaves them out, but taste/rubric learning uses them like any label."""
    ensure(con)
    score = int(score)
    if score not in (NOT_AI, 1, 2, 3, 4, 5):
        raise ValueError("score must be 1-5 or -1 (not about ham radio)")
    imp = con.execute("SELECT importance FROM items WHERE id=?", (int(item_id),)).fetchone()
    if imp is None:
        raise ValueError("no such story")
    con.execute("INSERT OR IGNORE INTO gold(item_id, score, ts, haiku, pick) VALUES(?,NULL,?,?,'own')", (int(item_id), int(time.time()), imp[0] or 0))
    set_label(con, item_id, score)


def labels(con, ids):
    """{item_id: your score} for the given stories (only ones you rated)."""
    ensure(con)
    ids = [int(i) for i in ids][:200]
    if not ids:
        return {}
    return {r[0]: r[1] for r in con.execute(f"SELECT item_id, score FROM gold WHERE score IS NOT NULL AND COALESCE(src,'')!='viewers' AND item_id IN ({','.join('?' * len(ids))})", ids)}


POOL_MIN_N, POOL_MIN_WITHIN1 = 20, 80   # viewers must already track your own ratings this well before their consensus may fill gaps


def pool_viewers(con, ratings, min_raters=2):
    """Opt-in: label stories YOU have not rated with the viewers' consensus (rounded average, at least `min_raters` people, 1-5 only).
    ratings = {item_id: [scores]} from share.py. Refuses unless the viewers already agree with your own labels. Returns (labelled, message)."""
    ensure(con)
    pairs = []
    for iid, sc in ratings.items():
        mine = con.execute("SELECT score FROM gold WHERE item_id=?", (iid,)).fetchone()
        if mine and mine["score"] is not None and mine["score"] >= 1 and sc:
            pairs.append((sum(sc) / len(sc), mine["score"]))
    if len(pairs) < POOL_MIN_N:
        return 0, f"Not enough overlap yet: viewers have rated {len(pairs)} of the stories you rated (need {POOL_MIN_N})."
    within = round(100 * sum(abs(a - b) <= 1 for a, b in pairs) / len(pairs))
    if within < POOL_MIN_WITHIN1:
        return 0, f"Viewers are within one star of you on only {within}% of stories (need {POOL_MIN_WITHIN1}%), so their ratings are not pooled."
    n = 0
    for iid, sc in ratings.items():
        if len(sc) < min_raters:
            continue
        cur = con.execute("UPDATE gold SET score=?, ts=?, src='viewers' WHERE item_id=? AND score IS NULL", (max(1, min(5, round(sum(sc) / len(sc)))), int(time.time()), iid))
        n += cur.rowcount
    con.commit()
    return n, f"Added {n} consensus labels from viewers (marked so they can be undone)."


def unpool_viewers(con):
    ensure(con)
    cur = con.execute("UPDATE gold SET score=NULL, src=NULL WHERE src='viewers'")
    con.commit()
    return cur.rowcount


def stats(con):
    ensure(con)
    rows = con.execute("SELECT g.score AS mine, g.haiku, length(i.snippet) AS n FROM gold g JOIN items i ON i.id=g.item_id "
                       "WHERE g.score IS NOT NULL AND g.pick IS NULL").fetchall()   # random sample only: active picks are hard cases and would skew the agreement numbers
    total = con.execute("SELECT count(*) FROM gold WHERE COALESCE(pick,'')!='own'").fetchone()[0]   # your Today ratings are not part of the sample
    rated = [r for r in rows if r["mine"] >= 1]
    out = {"total": total, "answered": len(rows), "rated": len(rated), "skipped": sum(1 for r in rows if r["mine"] == SKIP),
           "not_ai": sum(1 for r in rows if r["mine"] == NOT_AI)}
    if len(rated) < 5:
        return out

    def agree(rs):
        if not rs:
            return None
        return {"n": len(rs), "exact": round(100 * sum(r["mine"] == r["haiku"] for r in rs) / len(rs)),
                "within1": round(100 * sum(abs(r["mine"] - r["haiku"]) <= 1 for r in rs) / len(rs)),
                "bias": round(sum(r["haiku"] - r["mine"] for r in rs) / len(rs), 2)}   # + = scorer runs higher than you
    out["all"] = agree(rated)
    out["thin"] = agree([r for r in rated if (r["n"] or 0) < THIN])
    out["rich"] = agree([r for r in rated if (r["n"] or 0) >= THIN])
    conf = {}
    for r in rated:
        conf.setdefault(r["haiku"], {}).setdefault(r["mine"], 0)
        conf[r["haiku"]][r["mine"]] += 1
    out["confusion"] = {str(k): {str(a): b for a, b in sorted(v.items())} for k, v in sorted(conf.items())}   # scorer score -> {your score: count}
    return out


def report(con):
    s = stats(con)
    print(f"{s['answered']}/{s['total']} answered: {s['rated']} rated, {s['skipped']} skipped, {s['not_ai']} not about ham radio")
    if "all" not in s:
        print("rate at least 5 stories for a report")
        return
    for k in ("all", "thin", "rich"):
        a = s[k]
        if a:
            print(f"  {k:5} n={a['n']:3}  exact {a['exact']}%  within 1: {a['within1']}%  scorer minus you: {a['bias']:+}")
    print("  scorer -> yours:", s["confusion"])


if __name__ == "__main__":
    report(db.connect())
