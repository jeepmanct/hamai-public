#!/usr/bin/env python3
"""Who breaks stories, and who only repeats them?  (uses the duplicate groups dedupe.py already builds)

  leadtime.py [--apply]     weekly from tune_sources.py; --apply lets it mute clear copy-cats

For the last WINDOW_DAYS days, every group of stories about the same news from 2+ sources is ranked by publish time. Per source:
  firsts   groups where it was first (within JOINT_MIN minutes counts as first too)
  lag      median hours it was behind the first source, over the groups it was not first in
  copies   share of its stories that sit in a multi-source group
  unique   its stories that are in no multi-source group: nothing else had them
A REDUNDANT source is a copy-cat: at least MIN_GROUPS groups, first in under FIRST_MAX of them, median lag at least LAG_MIN hours, at least COPY_MIN of its stories
are copies, and it has no story of its own rated 4-5, nothing saved, no engagement. --apply mutes it (reversible in Admin > Source quality;
still collected, so it counts toward 'covered by N outlets'). Organization feeds (kind lab), research feeds, protected and locked sources are never touched.
A SCOOP is a source that was first on SCOOP_MIN+ groups whose best story is rated 4-5: shown in the Learning tab, never acted on.
"""
import json
import sys
import time

import db

WINDOW_DAYS, JOINT_MIN = 60, 30
MIN_GROUPS, FIRST_MAX, LAG_MIN, COPY_MIN, SCOOP_MIN = 12, 0.05, 6.0, 0.7, 3


def groups(con, now=None):
    """{group primary id: [(source, published, importance)]} for groups with 2+ distinct sources in the window."""
    now = now or int(time.time())
    since = now - WINDOW_DAYS * 86400
    g = {}
    for r in con.execute("SELECT id, group_id, source, published, importance FROM items WHERE published>=? AND group_id IS NOT NULL", (since,)):
        g.setdefault(r["group_id"], []).append((r["source"], r["published"], r["importance"] or 0))
    for gid in list(g):
        p = con.execute("SELECT source, published, importance FROM items WHERE id=?", (gid,)).fetchone()
        if p:
            g[gid].append((p["source"], p["published"], p["importance"] or 0))
        if len({s for s, _, _ in g[gid]}) < 2:
            del g[gid]
    return g


def compute(con, now=None):
    """{source: {'groups', 'firsts', 'lag', 'copies', 'unique', 'total', 'scoops'}}"""
    now = now or int(time.time())
    since = now - WINDOW_DAYS * 86400
    stats, in_group = {}, {}
    for gid, members in groups(con, now).items():
        first_t = min(t for _, t, _ in members)
        best = max(i for _, _, i in members)
        per_source = {}
        for s, t, _ in members:
            per_source[s] = min(t, per_source.get(s, t))
        for s, t in per_source.items():
            d = stats.setdefault(s, {"groups": 0, "firsts": 0, "lags": [], "scoops": 0})
            d["groups"] += 1
            if t - first_t <= JOINT_MIN * 60:
                d["firsts"] += 1
                if best >= 4:
                    d["scoops"] += 1
            else:
                d["lags"].append((t - first_t) / 3600)
        for s, _, _ in members:
            in_group[s] = in_group.get(s, 0) + 1
    totals = {r["source"]: r["n"] for r in con.execute("SELECT source, count(*) n FROM items WHERE published>=? GROUP BY source", (since,))}
    out = {}
    for s, d in stats.items():
        lags = sorted(d["lags"])
        total = totals.get(s, 0) or 1
        out[s] = {"groups": d["groups"], "firsts": d["firsts"], "scoops": d["scoops"], "lag": lags[len(lags) // 2] if lags else 0.0,
                  "copies": min(1.0, in_group.get(s, 0) / total), "total": totals.get(s, 0), "unique": max(0, total - in_group.get(s, 0))}
    return out


def redundant(d, own_best, saved, engaged):
    """Pure verdict on one source's numbers -> (bool, reason)."""
    if d["groups"] < MIN_GROUPS:
        return False, ""
    if d["firsts"] / d["groups"] >= FIRST_MAX or d["lag"] < LAG_MIN or d["copies"] < COPY_MIN or own_best >= 4 or saved or engaged:
        return False, ""
    return True, f"first on {d['firsts']} of {d['groups']} shared stories, typically {d['lag']:.0f} h behind, {d['copies']:.0%} of its stories are copies"


def run(con, apply=False, now=None):
    """-> {'redundant': [(source, reason, muted)], 'scoops': [(source, n)], 'table': stats}."""
    now = now or int(time.time())
    since = now - WINDOW_DAYS * 86400
    st = compute(con, now)
    kinds = {r["name"]: r["kind"] for r in con.execute("SELECT name, kind FROM sources")} if _has(con, "sources") else {}
    locked = {r["name"] for r in con.execute("SELECT name FROM sources WHERE tune_lock=1")} if _has(con, "sources") else set()
    tuned = {r["name"]: r["tune"] for r in con.execute("SELECT name, tune FROM sources")} if _has(con, "sources") else {}
    try:
        protected = {f["name"] for f in json.load(open(db.ROOT / "sources.json")).get("feeds", []) if f.get("protect")}
    except (OSError, ValueError):
        protected = set()
    out = []
    for s, d in sorted(st.items()):
        if kinds.get(s) in (None, "lab", "research") or s in protected or s in locked:
            continue
        own = con.execute("SELECT max(CASE WHEN group_id IS NULL OR group_id=id THEN importance END) b, max(saved) sv, max(read) rd FROM items WHERE source=? AND published>=?", (s, since)).fetchone()
        engaged = bool(own["rd"]) or bool(con.execute("SELECT 1 FROM feedback f JOIN items i ON i.id=f.item_id WHERE i.source=? AND f.vote>0 LIMIT 1", (s,)).fetchone()) if _has(con, "feedback") else bool(own["rd"])
        bad, why = redundant(d, own["b"] or 0, own["sv"] or 0, engaged)
        if bad:
            muted = tuned.get(s) == "muted"
            if apply and not muted:
                con.execute("UPDATE sources SET tune='muted' WHERE name=?", (s,))
                muted = True
            out.append((s, why, muted))
    if apply:
        con.commit()
    scoops = sorted(((s, d["scoops"]) for s, d in st.items() if d["scoops"] >= SCOOP_MIN), key=lambda x: -x[1])
    return {"redundant": out, "scoops": scoops, "table": st}


def _has(con, table):
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def main():
    apply = "--apply" in sys.argv
    res = run(db.connect(), apply=apply)
    print(f"{len(res['table'])} sources appear in shared stories")
    for s, why, muted in res["redundant"]:
        print(f"REDUNDANT {s}: {why}{'  [muted]' if muted and apply else ''}")
    for s, n in res["scoops"][:10]:
        print(f"SCOOPS    {s}: first on {n} big stories")


if __name__ == "__main__":
    main()
