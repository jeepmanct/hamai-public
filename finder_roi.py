#!/usr/bin/env python3
"""Which discovery finders earn their keep? Counts what each one found over the last 60 days and what became of it.

  finder_roi.py            print the table

A finder is the part of the hub that suggested something (the source scan, the deep scan, GitHub topic search, a blog's links, a recall miss ...),
read from the discovery's `extra.src`, else the prefix of its key, else its kind. Accept rate = accepted / (accepted + dismissed).
Who decided matters: your own accepts (and older ones nobody attributed) count at once, but an accept made by the triage tool counts as a success only
when it proved good (a source rated good, a follow promoted from its trial), as a failure when it did not (a poor source, a dropped trial), and not at all
while it is still on trial. Your dismissals always count. A finder therefore looks good because its finds were useful, not because triage picked them.
A finder with at least MIN_JUDGED judged finds and an accept rate under THROTTLE_RATE is THROTTLED: discover.add() still takes its finds
only when they score THROTTLE_MIN_SCORE or more, so a finder that mostly makes noise stops filling the queue. Nothing is switched off: a throttled
finder recovers by itself as soon as its accepts bring the rate back above the line. learning.py shows the table.
"""
import json
import time

import db

WINDOW_DAYS, MIN_JUDGED, THROTTLE_RATE, THROTTLE_MIN_SCORE, CACHE_SECS = 60, 30, 0.03, 8, 600
_cache = {"ts": 0, "throttled": set()}


def finder_of(kind, key, extra):
    try:
        ex = json.loads(extra) if str(extra or "").startswith("{") else {}
    except ValueError:
        ex = {}
    return str(ex.get("src") or (key or "").split(":")[0] or kind)


def stats(con, now=None):
    """{(kind, finder): {'found', 'accepted', 'dismissed', 'pending', 'rate'}} over the window."""
    now = now or int(time.time())
    out = {}
    triage_accepts, owner_accepts, verdicts = _attribution(con)
    for r in con.execute("SELECT id, kind, key, extra, status FROM discoveries WHERE ts>=?", (now - WINDOW_DAYS * 86400,)):
        d = out.setdefault((r["kind"], finder_of(r["kind"], r["key"], r["extra"])), {"found": 0, "accepted": 0, "dismissed": 0, "pending": 0, "on_trial": 0})
        d["found"] += 1
        if r["status"] == "accepted" and r["id"] in triage_accepts and r["id"] not in owner_accepts:
            v = verdicts.get(r["id"], "pending")
            d["accepted" if v == "good" else "dismissed" if v == "bad" else "on_trial"] += 1       # triage's accepts count only once they proved good or bad
        else:
            d["accepted" if r["status"] == "accepted" else "dismissed" if r["status"] == "dismissed" else "pending"] += 1
    for d in out.values():
        judged = d["accepted"] + d["dismissed"]
        d["rate"] = d["accepted"] / judged if judged else None
        d["judged"] = judged
    return out


def _attribution(con):
    """(ids the triage tool accepted, ids you accepted yourself, {id: good|bad|pending}). Tables that do not exist yet count as empty."""
    def ids(sql):
        try:
            return {r[0] for r in con.execute(sql)}
        except Exception:
            return set()
    triage_accepts = ids("SELECT id FROM triage_decisions WHERE decision='accept'")
    owner_accepts = ids("SELECT id FROM discover_feedback WHERE action='accept'")
    try:
        import outcomes
        verdicts = outcomes.discovery_verdicts(con) if triage_accepts else {}
    except Exception:
        verdicts = {}
    return triage_accepts, owner_accepts, verdicts


def throttled_set(con, now=None):
    return {k for k, d in stats(con, now).items() if d["judged"] >= MIN_JUDGED and d["rate"] is not None and d["rate"] < THROTTLE_RATE}


def allowed(con, kind, key, extra, score, now=None):
    """discover.add() asks this before queueing: False only for a throttled finder's find below THROTTLE_MIN_SCORE."""
    now = now or time.time()
    if now - _cache["ts"] > CACHE_SECS:
        try:
            _cache.update(ts=now, throttled=throttled_set(con, int(now)))
        except Exception:
            _cache.update(ts=now, throttled=set())
    return (kind, finder_of(kind, key, extra)) not in _cache["throttled"] or (score or 0) >= THROTTLE_MIN_SCORE


def main():
    con = db.connect()
    th = throttled_set(con)
    print(f"{'kind':9} {'finder':12} found  acc  dis  pend  trial  accept-rate")
    for (kind, f), d in sorted(stats(con).items(), key=lambda x: -x[1]["found"]):
        rate = "-" if d["rate"] is None else f"{d['rate']:.0%}"
        print(f"{kind:9} {f:12} {d['found']:5} {d['accepted']:4} {d['dismissed']:4} {d['pending']:5} {d['on_trial']:6}  {rate}{'  THROTTLED' if (kind, f) in th else ''}")


if __name__ == "__main__":
    main()
