#!/usr/bin/env python3
"""Ham software updates: the latest release of every program hamai follows (sources.json feeds of kind "code", mostly
GitHub releases.atom), with the version, date and the start of its release notes.

  software.py [--dry]     cron: every 30 minutes, after the collector. Pushes new releases of the programs you marked
                          "I run this" (the list is yours only: it is kept in meta 'software_mine' and never shared).

Pre-releases (rc, beta, alpha, nightly, dev...) are shown but never pushed.
"""
import html
import json
import re
import sys
import time
import tomllib

import db

PRE = re.compile(r"(?<![a-z])(rc\d*|beta|alpha|pre(-?release)?|nightly|dev|snapshot|test(ing)?|preview|canary|b\d+)(?![a-z])", re.I)
VER = re.compile(r"\bv?(\d+(?:\.\d+){1,3}(?:[-.+]?[a-z0-9]+)*)\b", re.I)
MINE_KEY, SEEN_KEY = "software_mine", "software_seen"


def code_feeds():
    try:
        return [f for f in json.load(open(db.ROOT / "sources.json"))["feeds"] if f.get("kind") == "code"]
    except (OSError, ValueError, KeyError):
        return []


def program(name):
    """'Hamlib releases' -> 'Hamlib'."""
    return re.sub(r"\s+(releases?|tags|commits|news|updates)$", "", name, flags=re.I).strip() or name


def repo(feed):
    m = re.match(r"(https://github\.com/[^/]+/[^/]+)/(releases|tags)\.atom", feed.get("url", ""))
    return m.group(1) if m else feed.get("site") or ""


def version(title, prog=""):
    t = title.replace(prog, " ") if prog else title
    m = VER.search(t)
    return m.group(1) if m else title.strip()[:40]


def notes(text, n=280):
    t = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    t = re.sub(r"\s+", " ", t).strip()
    return t[:n].rsplit(" ", 1)[0] + "…" if len(t) > n else t


def mine(con):
    r = con.execute("SELECT v FROM meta WHERE k=?", (MINE_KEY,)).fetchone()
    try:
        return set(json.loads(r[0])) if r else set()
    except ValueError:
        return set()


def set_mine(con, name, on):
    names = {f["name"] for f in code_feeds()}
    if name not in names:
        raise ValueError("unknown program")
    m = mine(con)
    (m.add if on else m.discard)(name)
    con.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (MINE_KEY, json.dumps(sorted(m))))
    con.commit()
    return sorted(m)


def catalog(con, days=730, per=4):
    """[{name, program, repo, releases: [{title, version, url, published, notes, pre}], latest}] newest release first.
    Programs with no release in `days` are left out."""
    feeds = code_feeds()
    if not feeds:
        return []
    by = {f["name"]: f for f in feeds}
    since = int(time.time()) - days * 86400
    rows = con.execute(f"SELECT source, title, url, published, snippet, summary, importance FROM items WHERE source IN ({','.join('?' * len(by))}) AND published >= ? "
                       "ORDER BY published DESC", (*by, since)).fetchall()
    out = {}
    for r in rows:
        e = out.setdefault(r["source"], [])
        if len(e) < per:
            prog = program(r["source"])
            e.append({"title": r["title"], "version": version(r["title"], prog), "url": r["url"], "published": r["published"],
                      "notes": notes(r["summary"] or r["snippet"]), "importance": r["importance"] or 0, "pre": bool(PRE.search(r["title"]) or PRE.search(r["url"].rsplit("/", 1)[-1]))})
    res = []
    for name, rel in out.items():
        stable = next((x for x in rel if not x["pre"]), None)
        res.append({"name": name, "program": program(name), "repo": repo(by[name]), "releases": rel, "latest": rel[0], "stable": stable})
    return sorted(res, key=lambda x: -x["latest"]["published"])


def api(con, owner=False):
    c = catalog(con)
    out = {"programs": c, "count": len(c), "followed": len(code_feeds()),
           "week": sum(1 for p in c if p["latest"]["published"] >= time.time() - 7 * 86400)}
    if owner:
        m = mine(con)
        out["mine"] = sorted(m)
        for p in c:
            p["mine"] = p["name"] in m
    return out


def alerts(con, cfg, dry=False):
    """Push each new non-pre-release of the programs you run (once per release URL). Returns what was (or would be) pushed."""
    import watch
    m = mine(con)
    row = con.execute("SELECT v FROM meta WHERE k=?", (SEEN_KEY,)).fetchone()
    last = int(row[0]) if row else int(time.time()) - 86400
    sent = []
    if m:
        rows = con.execute(f"SELECT source, title, url, published, snippet, summary, fetched FROM items WHERE source IN ({','.join('?' * len(m))}) AND fetched > ? "
                           "ORDER BY published", (*m, last)).fetchall()
        for r in rows:
            if PRE.search(r["title"]) or PRE.search(r["url"].rsplit("/", 1)[-1]) or r["published"] < time.time() - 14 * 86400:
                continue
            prog = program(r["source"])
            title = f"{prog} {version(r['title'], prog)} is out"
            sent.append(title)
            if not dry:
                watch.notify(cfg, "sw:" + r["url"], title, notes(r["summary"] or r["snippet"], 220) or r["title"], con, tags=["floppy_disk"], kind="software", click=r["url"])
    if not dry:
        mx = con.execute("SELECT MAX(fetched) FROM items").fetchone()[0] or int(time.time())
        con.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (SEEN_KEY, str(mx)))
        con.commit()
    return sent


def main():
    dry = "--dry" in sys.argv
    con = db.connect()
    cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    c = catalog(con)
    sent = alerts(con, cfg, dry)
    print(f"software: {len(c)} programs with releases, {len(mine(con))} marked as yours, {len(sent)} pushed" + (f": {', '.join(sent)}" if sent else ""))


if __name__ == "__main__":
    main()
