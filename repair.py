#!/usr/bin/env python3
"""Source repair: when a feed has been failing for a while, look for the fix and queue it in Discover for one-click approval.

Ladder, cheapest first, all plain code (no AI, no cost):
  1. the same URL, following redirects: the feed may simply have moved
  2. the site's own homepage: <link rel="alternate"> tags and the usual /feed, /rss.xml, /atom.xml paths (discover.verify_site)
  3. nothing works and the feed has not produced anything for 21+ days: propose removing it
Every candidate must parse as a feed and contain a post from the last 60 days. Nothing is changed until you press Apply.
Skipped on purpose: Reddit (rate-limits are expected), YouTube/Bluesky (outages are brief), HTML-scraped sources.
Called as a Discover step (see discover.py), so it runs with the regular scans.
"""
import json
import time
import urllib.parse as up

import collector
import db
import discover

SKIP_HOSTS = ("reddit.com", "youtube.com", "bsky.app")


def looks_alive(url):
    """Parsed entries + a post in the last 60 days -> (entries) else None."""
    text, final = discover.safe_get(url, 2_000_000)
    entries = collector.parse_feed(text)
    stamps = [collector.parse_date(e[2]) for e in entries if e[0]]
    if entries and stamps and max(stamps) > time.time() - 60 * 86400:
        return final, entries
    return None


def propose(feed, last_ok_age_days):
    """-> (new_url or None, reason) or None when nothing can be said."""
    old = feed["url"]
    try:
        hit = looks_alive(old)
        if hit and hit[0].rstrip("/") != old.rstrip("/"):
            return hit[0], "the feed URL now redirects here"
        if hit:
            return None   # it works from here: the failure was transient
    except Exception:
        pass
    p = up.urlparse(old)
    for site in dict.fromkeys([f"{p.scheme}://{p.netloc}/", f"{p.scheme}://{p.netloc}/{p.path.strip('/').split('/')[0]}"]):
        if site.endswith("//"):
            continue
        try:
            found = discover.verify_site(site)
        except Exception:
            found = None
        if found and found[1].rstrip("/") != old.rstrip("/"):
            return found[1], f"the site now offers this working feed (latest post: {found[2][0][0][:70]!r})"
    if last_ok_age_days is not None and last_ok_age_days >= 21:
        return None, f"no working feed found and nothing collected for {int(last_ok_age_days)} days"
    return None


def find_repairs(con, cap=5):
    cfg = json.load(open(db.ROOT / "sources.json"))
    feeds = {f["name"]: f for f in cfg["feeds"]}
    n = 0
    now = time.time()
    for r in con.execute("SELECT name, fails, last_ok, last_error FROM sources WHERE fails>=3 ORDER BY fails DESC"):
        f = feeds.get(r["name"])
        if not f or any(h in f["url"] for h in SKIP_HOSTS) or n >= cap:
            continue
        age = (now - r["last_ok"]) / 86400 if r["last_ok"] else None
        res = propose(f, age)
        if not res:
            continue
        new, why = res
        ev = f"{r['fails']} failed runs in a row ({(r['last_error'] or '')[:80]}); {why}"
        extra = json.dumps({"fix": 1, "name": r["name"], "old": f["url"], "new": new})
        n += discover.add(con, "fix", f"fix:{r['name']}:{new or 'retire'}", f"{r['name']}: " + ("update feed address" if new else "remove dead source"),
                          new or f["url"], ("Replace " + f["url"] + " with " + new) if new else "Stop collecting from this source.", ev, 8 if new else 6, extra)
    con.commit()
    return n


def apply(con, r):
    """Called from discover.accept for kind 'fix'. Edits sources.json (with a backup) and resets the failure count."""
    import shutil
    ex = json.loads(r["extra"])
    path = db.ROOT / "sources.json"
    cfg = json.load(open(path))
    feed = next((f for f in cfg["feeds"] if f["name"] == ex["name"] and f["url"] == ex["old"]), None)
    if not feed:
        raise ValueError("that source has changed since; nothing to fix")
    if ex["new"]:
        p = up.urlparse(ex["new"])
        if p.scheme not in ("http", "https") or not discover.public_host(p.hostname or ""):
            raise ValueError("bad feed url")
        feed["url"] = ex["new"]
        note = "Feed address updated; the next collector run (within 30 min) uses it."
    else:
        cfg["feeds"].remove(feed)
        note = "Source removed (its past stories stay)."
    shutil.copy(path, path.with_suffix(".json.bak-disc"))
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=1))
    tmp.replace(path)
    con.execute("UPDATE sources SET fails=0, last_error='' WHERE name=?", (ex["name"],))
    return note
