#!/usr/bin/env python3
"""Weekly source auto-tuning from the last 30 days of ratings, saves and follows.

  tune_sources.py [--dry]    cron: Mondays
Thresholds are for the rubric scale (average story about 2.8, 16% rated 4-5); they were 2.3 / 5% / 35% before the rubric (meta rubric_since marks the switch).
Only stories collected after that switch are counted, and a source with fewer than 6 of them is left as it is, so the two scales never mix.
Mute  = hide from the News feed, digest and push alerts (still collected, so it can recover). Needs 15+ rated stories,
        <8% rated 4-5 stars, average under 2.75, nothing saved, nothing matching a followed topic. Organization feeds (kind lab) and research feeds are never muted.
Boost = rank higher in Top and the digest. Needs 10+ stories and 50%+ rated 4-5 stars, or 2+ saved.
Early mute (so a new feed doesn't need weeks of data; only for feeds added with a `since` date in sources.json): 6+ stories, average under 2.55, none rated 4-5, at most a quarter rated 3+, nothing saved or followed.
Noise mute: 10+ stories seen and 60%+ of them removed by the scorer as not about ham radio (counted in the `dropped` table).
Sources whose tune_lock is 1 (set from the Admin tab), feeds marked "protect": true in sources.json, and feeds no longer being fetched are left alone.
"""
import json
import sys
import time
import tomllib

import db
import watch

MIN_MUTE, MIN_BOOST = 15, 10
EARLY_N, EARLY_AVG, EARLY_MID_SHARE, NOISE_N, NOISE_SHARE = 6, 2.55, 0.25, 10, 0.6
MUTE_AVG, MUTE_SIG, BOOST_SIG = 2.75, 0.08, 0.5      # rubric scale


def decide(r, kind, followed_hits, dropped=0, probation=False):
    n, hi, avg, saved = r["n"], r["hi"] or 0, r["avg"] or 0, r["saved"] or 0
    mid = r["mid"] if "mid" in r.keys() and r["mid"] is not None else n   # stories rated 3+ (unknown = assume plenty, so the early rule can't fire)
    sig = hi / n if n else 0
    can_mute = kind not in ("lab", "research") and not saved and not followed_hits
    if can_mute and n >= MIN_MUTE and sig < MUTE_SIG and avg < MUTE_AVG:
        return "muted", f"{n} stories, {sig:.0%} rated 4-5, avg {avg:.1f}, none saved"
    if can_mute and probation and n >= EARLY_N and avg < EARLY_AVG and hi == 0 and mid <= max(1, EARLY_MID_SHARE * n):
        return "muted", f"{n} stories, avg {avg:.1f}, none rated 4-5, {mid} rated 3+"
    if can_mute and probation and n + dropped >= NOISE_N and dropped / (n + dropped) >= NOISE_SHARE:
        return "muted", f"{dropped} of {n + dropped} stories removed as not about ham radio"
    if (n >= MIN_BOOST and sig >= BOOST_SIG) or saved >= 2:
        return "boost", f"{n} stories, {sig:.0%} rated 4-5, {saved} saved"
    return "", ""


def main():
    dry = "--dry" in sys.argv
    con = db.connect()
    cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    since = int(time.time()) - 30 * 86400
    row = con.execute("SELECT v FROM meta WHERE k='rubric_since'").fetchone()
    scored_since = int(float(row[0])) if row else 0     # only stories collected under the current importance scale count
    follows = [t[0] for t in con.execute("SELECT term FROM follows")]
    kinds = {r["name"]: r["kind"] for r in con.execute("SELECT name, kind FROM sources")}
    fetching = {r["name"] for r in con.execute("SELECT name FROM sources WHERE last_run>?", (int(time.time()) - 2 * 86400,))}   # removed feeds stop updating
    feeds = json.load(open(db.ROOT / "sources.json")).get("feeds", [])
    probation = {f["name"] for f in feeds if f.get("since")}
    protected = {f["name"] for f in feeds if f.get("protect")}
    locked = {r["name"] for r in con.execute("SELECT name FROM sources WHERE tune_lock=1")}
    current = {r["name"]: r["tune"] for r in con.execute("SELECT name, tune FROM sources")}
    changes = []
    drops = {r["source"]: r["d"] for r in con.execute("SELECT source, count(*) d FROM dropped WHERE ts>=? GROUP BY source", (since,))}
    for r in con.execute("SELECT source, count(*) n, sum(importance>=4) hi, sum(importance>=3) mid, avg(CASE WHEN importance>0 THEN importance END) avg, "
                         "sum(saved) saved FROM items WHERE published>=? AND fetched>=? AND enriched=2 GROUP BY source", (since, scored_since)).fetchall():
        name = r["source"]
        if name in locked or name not in kinds or name in protected or name not in fetching:
            continue
        if scored_since and r["n"] < EARLY_N:
            continue   # too few stories on the new scale to judge: leave the source as it is
        hits = 0
        if follows:
            like = " OR ".join("title LIKE ? OR tags LIKE ?" for _ in follows)
            args = [name, since]
            for t in follows:
                args += ["%" + t + "%", '%"' + t + '"%']
            hits = con.execute(f"SELECT count(*) FROM items WHERE source=? AND published>=? AND ({like})", args).fetchone()[0]
        new, why = decide(r, kinds[name], hits, drops.get(name, 0), name in probation)
        if new != (current.get(name) or ""):
            changes.append((name, current.get(name) or "", new, why))
            if not dry:
                con.execute("UPDATE sources SET tune=? WHERE name=?", (new, name))
    if not dry:
        con.commit()
    for name, old, new, why in changes:
        print(f"{name}: {old or 'normal'} -> {new or 'normal'} ({why})")
        if new == "muted" and not dry:
            watch.notify(cfg, f"tune:{name}:{time.strftime('%Y-%W')}", f"Hub: muted {name}",
                         f"{why}. Unmute in Admin > Source quality if you disagree.", con)
    if not changes:
        print("no changes")
    try:   # settings that adjust themselves a step a week from the app's own results (tuner.py)
        import tuner
        for n in tuner.run(con, dry=dry):
            print(n)
    except Exception as ex:
        print(f"tuner failed: {type(ex).__name__}: {ex}")
    try:   # feeds muted for 4+ weeks with no sign of life from you stop being collected at all (retire.py)
        import retire
        gone = retire.run(con, apply=not dry)
        for c in gone:
            print(f"{c['name']}: retired (muted {c['days']} days, about ${c['saving']}/month of scoring saved)")
        if gone and not dry:
            watch.notify(cfg, f"retire:{time.strftime('%Y-%W')}", f"Hub: stopped collecting {len(gone)} source{'s' if len(gone) != 1 else ''}",
                         ", ".join(c["name"] for c in gone) + ". They were muted for 4+ weeks and you never opened, saved or rated them. Admin > Source quality brings one back.", con)
    except Exception as ex:
        print(f"retirement failed: {type(ex).__name__}: {ex}")
    try:   # copy-cat sources (always hours behind the original, nothing of their own) are muted too; see leadtime.py for the strict rule
        import leadtime
        for name, why, muted in leadtime.run(con, apply=not dry)["redundant"]:
            print(f"{name}: redundant ({why}){' -> muted' if muted and not dry else ''}")
            if muted and not dry:
                watch.notify(cfg, f"leadtime:{name}:{time.strftime('%Y-%W')}", f"Hub: muted {name}",
                             f"{why}. Unmute in Admin > Source quality if you disagree.", con)
    except Exception as ex:
        print(f"lead-time check failed: {type(ex).__name__}: {ex}")


if __name__ == "__main__":
    main()
