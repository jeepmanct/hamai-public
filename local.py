"""The Local tab: NWS alerts for your zone, the week's local nets and meetings, recent posts from local feeds and, in Connecticut, the CT ARES level.
Local feeds are the sources.json feeds marked "local": true.

  - CT ARES level: the "Current status: Level N – ..." line on https://ctares.org/ (page title).
  - NWS: https://api.weather.gov/alerts/active?zone=<nws_zone from config.toml> (free, no key).
  - Nets: local_nets.json (times in the station's time zone,
    simple RRULEs: FREQ=WEEKLY;BYDAY=TU or FREQ=MONTHLY;BYDAY=2TH).
A failed source leaves its part empty and adds a short note to "errors".
"""
import html
import json
import re
import time
from datetime import datetime, timedelta

import requests

import db
import region

UA = {"User-Agent": "hamai/0.1 (personal ham radio news reader)"}
CTARES = "https://ctares.org/"
NWS_ZONE = region.NWS_ZONE
NWS = f"https://api.weather.gov/alerts/active?zone={NWS_ZONE}"
TZ = region.TZ
DAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


def parse_level(page):
    """ctares.org HTML -> 'Level 0 – Inactive' (or '' when the line is missing)."""
    t = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
    text = html.unescape(re.sub(r"\s+", " ", t.group(1) if t else page[:20000]))
    m = re.search(r"Current status:\s*(Level\s*\d[^<|]{0,60})", text, re.I)
    return m.group(1).strip(" -–") if m else ""


def parse_alerts(d):
    out = []
    for f in (d or {}).get("features", []):
        p = f.get("properties") or {}
        out.append({"event": p.get("event", ""), "headline": p.get("headline", ""), "severity": p.get("severity", ""),
                    "ends": p.get("ends") or p.get("expires") or "", "url": "https://alerts.weather.gov/search?zone=" + NWS_ZONE})
    return out


def _occurs(rule, first, day):
    """True when the RRULE (WEEKLY;BYDAY=XX or MONTHLY;BYDAY=nXX) has an occurrence on date `day`, on or after `first`."""
    if day < first.date():
        return False
    parts = dict(p.split("=", 1) for p in rule.split(";") if "=" in p)
    by = parts.get("BYDAY", "")
    m = re.fullmatch(r"(-?\d)?([A-Z]{2})", by)
    if not m or DAYS.get(m.group(2)) != day.weekday():
        return False
    if parts.get("FREQ") == "WEEKLY":
        return True
    if parts.get("FREQ") == "MONTHLY":
        n = int(m.group(1) or 1)
        if n > 0:
            return (day.day - 1) // 7 + 1 == n
        return (day + timedelta(days=7)).month != day.month   # -1 = last such weekday
    return False


def upcoming(events, now=None, days=8):
    """Expand the schedule into [{name, start (iso, local), mins, where, desc}] for the next `days` days, soonest first."""
    now = now or datetime.now(TZ)
    out = []
    for e in events:
        try:
            first = datetime.strptime(e["start"], "%Y%m%dT%H%M%S").replace(tzinfo=TZ)
        except (KeyError, ValueError):
            continue
        for k in range(days):
            day = (now + timedelta(days=k)).date()
            if not _occurs(e.get("rrule", ""), first, day):
                continue
            start = datetime.combine(day, first.timetz())
            end = start + timedelta(minutes=int(e.get("mins", 30)))
            if end < now:
                continue
            out.append({"name": e.get("name", ""), "start": start.isoformat(), "mins": int(e.get("mins", 30)),
                        "where": e.get("where", ""), "desc": e.get("desc", ""), "live": start <= now < end})
    return sorted(out, key=lambda x: x["start"])


def local_feeds():
    try:
        return [f for f in json.load(open(db.ROOT / "sources.json"))["feeds"] if f.get("local")]
    except (OSError, ValueError, KeyError):
        return []


def recent_posts(names, days=21, limit=40, snippets=False):
    if not names:
        return []
    con = db.connect()
    rows = con.execute(f"SELECT id, title, url, source, published{', snippet' if snippets else ''} FROM items WHERE source IN ({','.join('?' * len(names))}) "
                       "AND published >= ? ORDER BY published DESC LIMIT ?", (*names, int(time.time()) - days * 86400, limit))
    return [dict(r) for r in rows]


DOWN = re.compile(r"\b(down|off[- ]?(the[- ])?air|offline|off[- ]line|not working|out of service|outage|dead|failed|failure|no power|on battery|"
                  r"intermittent|problems?|issues?|silent)\b", re.I)
UP = re.compile(r"\b(back (up|on(line| the air| air)?|in service)|restored|working again|is up|up again|fixed|repaired|returned to service|"
                r"operational again|now (up|working|operational)|in (full )?(working )?use|working fine|working normally|full working)\b", re.I)
SENT = re.compile(r"(?<=[.!?])\s+|\s+(?=The [A-Z0-9]{4,6}\b)|\n+")   # mailing-list snippets often lose their full stops: also split before "The W1AAA"


def classify(text, pat=None):
    """'up' / 'down' / 'mention' for one post about a repeater. With pat (the repeater's call), only the title and the sentences that
    name it count, so 'KB1AAA is down ... The W1AAA is in full working use' is down for KB1AAA and up for W1AAA."""
    parts = [x for x in SENT.split(text) if pat is None or pat.search(x)] or [text]
    if any(UP.search(x) for x in parts):
        return "up"
    if any(DOWN.search(x) for x in parts):
        return "down"
    return "mention"


HOLD_DAYS = 10


def repeater_status(repeaters, posts, now=None):
    """Each repeater with the post that decides its state: 'down' (a recent outage report with no later 'back up'), 'up', 'mention'
    (named in a post, e.g. a net held on it) or 'quiet'. posts: [{title, snippet, url, source, published}] newest first."""
    now = now or time.time()
    out = []
    for r in repeaters:
        call = re.escape(r["call"].split("-")[0])
        pat = re.compile(r"(?<![A-Z0-9])" + call + r"(?![A-Z0-9])", re.I)
        hits = [p for p in posts if pat.search(p["title"] + " " + (p.get("snippet") or "")[:600])]
        kinds = [(p, classify(p["title"] + ".\n" + (p.get("snippet") or "")[:600], pat)) for p in hits]
        down = next((p for p, k in kinds if k == "down"), None)
        up = next((p for p, k in kinds if k == "up"), None)
        if down and (not up or up["published"] < down["published"]) and now - down["published"] < HOLD_DAYS * 86400:
            st, hit = "down", down            # a down report holds until someone posts that it is back (or HOLD_DAYS pass)
        elif up and now - up["published"] < HOLD_DAYS * 86400:
            st, hit = "up", up
        elif hits:
            st, hit = "mention", hits[0]
        else:
            st, hit = "quiet", None
        out.append({**r, "state": st, "post": {k: hit[k] for k in ("title", "url", "source", "published")} if hit else None,
                    "latest": {k: hits[0][k] for k in ("title", "url", "source", "published")} if hits and hits[0] is not hit else None})
    order = {"down": 0, "up": 1, "mention": 2, "quiet": 3}
    return sorted(out, key=lambda x: (order[x["state"]], -(x["post"]["published"] if x["post"] else 0)))


def get(now=None):
    out = {"fetched": int(time.time()), "level": "", "level_src": CTARES, "alerts": [], "nets": [], "posts": [], "feeds": [], "repeaters": [], "errors": [],
           "area": region.AREA, "tz": region.TZ_NAME, "tz_label": region.TZ_LABEL, "ct": region.STATE == "CT", "zone": NWS_ZONE,
           "credit": ("CT ARES status from ctares.org, a" if region.STATE == "CT" else "A") + "lerts from the National Weather Service, nets from local_nets.json."}
    try:
        if region.STATE == "CT":
            r = requests.get(CTARES, headers={**UA, "User-Agent": "Mozilla/5.0 " + UA["User-Agent"]}, timeout=20)
            r.raise_for_status()
            out["level"] = parse_level(r.text)
    except Exception as ex:
        out["errors"].append(f"ctares: {type(ex).__name__}")
    try:
        if NWS_ZONE:
            r = requests.get(NWS, headers={**UA, "Accept": "application/geo+json"}, timeout=20)
            r.raise_for_status()
            out["alerts"] = parse_alerts(r.json())
    except Exception as ex:
        out["errors"].append(f"nws: {type(ex).__name__}")
    try:
        out["nets"] = upcoming(json.load(open(db.ROOT / "local_nets.json"))["events"], now)
    except Exception as ex:
        out["errors"].append(f"nets: {type(ex).__name__}")
    feeds = local_feeds()
    out["feeds"] = [{"name": f["name"], "url": f.get("site") or f["url"]} for f in feeds]
    try:
        out["posts"] = recent_posts([f["name"] for f in feeds])
    except Exception as ex:
        out["errors"].append(f"posts: {type(ex).__name__}")
    try:
        reps = json.load(open(db.ROOT / "local_repeaters.json"))["repeaters"]
        out["repeaters"] = repeater_status(reps, recent_posts([f["name"] for f in feeds], days=30, limit=400, snippets=True))
    except Exception as ex:
        out["errors"].append(f"repeaters: {type(ex).__name__}")
    return out


if __name__ == "__main__":
    print(json.dumps(get(), indent=1)[:3000])
