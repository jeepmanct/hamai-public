#!/usr/bin/env python3
"""Effective rating = Haiku's 1-5 importance + a boost that Haiku could not know when it scored the story alone:

  coverage  how many distinct outlets reported the same news (dedupe groups):  2 -> +0.5, 3 -> +1, 4+ -> +1.5
  thread    part of a developing story with 3+ stories (threads.py):            +0.5
  feedback  your thumbs up/down/saves on the story's source and tags (feedback.py), plus the validated taste model (taste.py): -1.5 .. +1.5, sorting only (items.fb)

Coverage and thread go in items.boost (shown as the rating), feedback in items.fb, a plain-English reason in items.why; recomputed for the last 7 days at the end of every dedupe run. Sorting uses
importance + boost; the cards show round(importance + boost), at most one star above Haiku's score and never above 5, as the rating.

  rank.py    cron via dedupe.py (every 3 hours); run by hand to recompute now
"""
import re
import time

import db

WINDOW_DAYS = 7


def coverage_boost(n_sources):
    return 0.0 if n_sources < 2 else 0.5 if n_sources == 2 else 1.0 if n_sources == 3 else 1.5


def effective(importance, boost):
    """Whole-star rating shown on a card (0 stays 0: unscored)."""
    if not importance:
        return 0
    return max(1, min(5, importance + 1, int(importance + (boost or 0) + 0.5)))   # coverage lifts a card at most one star


def compute(con, now=None):
    now = now or int(time.time())
    since = now - WINDOW_DAYS * 86400
    sources = {}      # group primary id -> set of outlets (primary + members)
    for r in con.execute("SELECT id, group_id, source FROM items WHERE published>=? AND group_id IS NOT NULL", (since,)):
        sources.setdefault(r["group_id"], set()).add(r["source"])
    threads = {r[0]: r[1] for r in con.execute(
        "SELECT thread_id, count(*) FROM items WHERE thread_id IS NOT NULL AND published>=? GROUP BY thread_id", (since,))}
    boost, why = {}, {}
    for r in con.execute("SELECT id, source, thread_id FROM items WHERE published>=? AND enriched=2", (since,)):
        parts, b = [], 0.0
        n = len(sources.get(r["id"], set()) | {r["source"]}) if r["id"] in sources else 1
        if coverage_boost(n):
            b += coverage_boost(n)
            parts.append(f"+{coverage_boost(n):g} covered by {n} outlets")
        if r["thread_id"] and threads.get(r["thread_id"], 0) >= 3:
            b += 0.5
            parts.append("+0.5 part of a developing story")
        if b:
            boost[r["id"]] = b
        if parts:
            why[r["id"]] = parts
    fb = {}
    try:
        import feedback
        fb = feedback.boosts(con, since, now)
    except ImportError:
        pass
    try:   # the local taste model (taste.py) nudges sorting only, and only once it has proven itself on stories it had not seen
        import taste
        for i, (adj, why_t) in taste.adjust(con, since, now).items():
            cur = fb.get(i, (0.0, ""))
            fb[i] = (round(max(-1.5, min(1.5, cur[0] + adj)), 2), cur[1] or why_t)
    except Exception as ex:
        print(f"rank: taste model skipped: {type(ex).__name__}: {ex}")
    con.execute("UPDATE items SET boost=0, fb=0, why='' WHERE published>=? AND (boost!=0 OR fb!=0 OR why!='')", (since,))
    for i in set(boost) | set(fb) | set(why):
        parts = list(why.get(i, []))
        if i in fb:
            parts.append(f"{fb[i][0]:+g} {fb[i][1]} (sorting only)")
        con.execute("UPDATE items SET boost=?, fb=?, why=? WHERE id=?",
                    (round(boost.get(i, 0), 2), fb.get(i, (0, ""))[0], " · ".join(parts), i))
    con.commit()
    return len(set(boost) | set(fb))


if __name__ == "__main__":
    print(f"rank: boosted {compute(db.connect())} stories")


def _words(title):
    return {w for w in re.findall(r"[a-z0-9]{4,}", (title or "").lower())}


def same_story(title, other_titles, threshold=0.6, min_shared=3):
    """Cheap test for 'the same news, worded differently' on stories the dedupe job has not grouped (it runs every 3 hours): at least min_shared
    meaningful words, and most of the shorter title's words appear in the other title ('Icom IC-7300MK2 now shipping' vs 'The new Icom IC-7300MK2 is now shipping in the US')."""
    a = _words(title)
    for b in map(_words, other_titles):
        shared = len(a & b)
        if shared >= min_shared and shared / min(len(a), len(b)) >= threshold:
            return True
    return False


EVENT_SIM = 0.77   # meaning-vector cosine: same-event pairs measured 0.79-0.86 on 2026-11-10, the closest unrelated pair 0.73


def one_per_event(items, limit, vecs=None):
    """Top lists show an event once. A big story is reported by dozens of outlets and the dedupe job misses differently worded copies, so five
    cards about the same IPO crowded out everything else. Keeps the first (best-ranked) story of each event, where an event is a developing-story thread
    a near-identical headline, or (when vecs {id: unit vector} is given) a story whose meaning vector is within EVENT_SIM of a kept one; the rest become
    'also' links on the kept card. items must already be sorted best first. -> (kept, hidden count)"""
    kept, threads, titles, hidden = [], {}, [], 0
    for i in items:
        host = threads.get(i.get("thread_id")) if i.get("thread_id") else None
        if host is None:
            for k in kept:
                if same_story(i["title"], [k["title"]]) or (vecs and i["id"] in vecs and k["id"] in vecs and float(vecs[i["id"]] @ vecs[k["id"]]) >= EVENT_SIM):
                    host = k
                    break
        if host is not None:
            host.setdefault("also", []).append({"title": i["title"], "source": i["source"], "url": i["url"]})
            host["event_n"] = host.get("event_n", 1) + 1
            hidden += 1
            continue
        if len(kept) < limit:
            kept.append(i)
            if i.get("thread_id"):
                threads[i["thread_id"]] = i
    return kept, hidden

