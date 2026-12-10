#!/usr/bin/env python3
"""One door for every push notification: quiet hours, per-type on/digest/off, and batching.

  notifier.py --flush    cron: hourly. Sends pushes held during quiet hours once they end, and the daily digest after 08:00.
Types: story, search, discovery, status, system, open, suggest, expiry, report, onair. status and system (outages, hub errors)
are urgent and ignore quiet hours; everything else waits. Settings live in the meta table (key 'notif'), edited in Admin.
"""
import json
import sys
import time
import tomllib
from zoneinfo import ZoneInfo
import datetime as dt

import requests

import db

LOCAL = ZoneInfo("America/New_York")
TYPES = {   # kind -> (label, urgent)
    "story": ("High-importance stories", False), "search": ("Saved-search matches", False), "discovery": ("New discoveries", False),
    "status": ("Claude API outages", True), "system": ("Hub problems (jobs, disk, budget)", True),
    "open": ("Share link opened", False), "suggest": ("Suggestions from share-link viewers", False), "expiry": ("Share links about to expire", False), "report": ("Weekly reports", False),
    "onair": ("Contests and DXpeditions you follow", False),
    "software": ("New releases of software you run", False),
    "dx": ("DX watch list spots", False),
    "regulatory": ("New FCC amateur radio filings", False),
    "follow": ("Updates to stories you follow", False),
}
DEFAULT = {"quiet": {"on": False, "start": "22:00", "end": "07:00"}, "types": {}, "digest_hour": 8}


def settings(con):
    row = con.execute("SELECT v FROM meta WHERE k='notif'").fetchone()
    s = json.loads(row[0]) if row else {}
    return {"quiet": {**DEFAULT["quiet"], **s.get("quiet", {})}, "types": s.get("types", {}), "digest_hour": s.get("digest_hour", 8)}


def save(con, s):
    q = s.get("quiet", {})
    for k in ("start", "end"):
        t = str(q.get(k, ""))
        h, m = t.split(":")
        if not (0 <= int(h) < 24 and 0 <= int(m) < 60):
            raise ValueError("bad time")
    types = {k: v for k, v in (s.get("types") or {}).items() if k in TYPES and v in ("now", "digest", "off")}
    con.execute("INSERT OR REPLACE INTO meta VALUES('notif', ?)", (json.dumps({"quiet": {"on": bool(q.get("on")), "start": q["start"], "end": q["end"]}, "types": types}),))
    con.commit()


def in_quiet(q, now=None):
    if not q.get("on"):
        return False
    t = (now or dt.datetime.now(LOCAL)).strftime("%H:%M")
    a, b = q["start"], q["end"]
    return (a <= t < b) if a <= b else (t >= a or t < b)


def _post(cfg, title, message, click=None, tags=None):
    topic = cfg.get("ntfy_topic")
    if not topic:
        return False
    body = {"topic": topic, "title": title[:120], "message": message[:400]}
    if click:
        body["click"] = click
    if tags:
        body["tags"] = list(tags)
    requests.post("https://ntfy.sh/", timeout=15, json=body).raise_for_status()
    return True


def log_send(con, kind, title, result):
    """One row per push attempt (sent / queued / off / failed) so the Admin tab can show what each type really sends. Never raises."""
    try:
        con.execute("CREATE TABLE IF NOT EXISTS notif_log (ts INTEGER NOT NULL, kind TEXT NOT NULL, title TEXT, result TEXT NOT NULL)")
        con.execute("INSERT INTO notif_log(ts,kind,title,result) VALUES(?,?,?,?)", (int(time.time()), kind, str(title)[:120], result))
        con.commit()
    except Exception:
        pass


def send(cfg, kind, title, message, con=None, click=None, tags=None, force=False):
    """'sent', 'queued' or 'off'. Raises on a network failure when it actually tries to post, so callers can retry later."""
    own = con is None
    con = con or db.connect()
    try:
        s = settings(con)
        mode = s["types"].get(kind, "now")
        if not force:
            if mode == "off":
                log_send(con, kind, title, "off")
                return "off"
            urgent = TYPES.get(kind, ("", False))[1]
            if mode == "digest" or (in_quiet(s["quiet"]) and not urgent):
                con.execute("INSERT INTO notif_queue(ts,kind,title,message,click,tags,reason) VALUES(?,?,?,?,?,?,?)",
                            (int(time.time()), kind, title, message, click or "", ",".join(tags or []), "digest" if mode == "digest" else "quiet"))
                con.commit()
                log_send(con, kind, title, "queued")
                return "queued"
        try:
            _post(cfg, title, message, click, tags)
        except Exception:
            log_send(con, kind, title, "failed")
            raise
        log_send(con, kind, title, "sent")
        return "sent"
    finally:
        if own:
            con.close()


SUGGEST_WEEK_MIN = 4   # a non-urgent type that pushes immediately this many times a week is better as a daily digest


def stats(con, now=None):
    """[{kind, label, urgent, mode, week, month, last_ts, last_title}] for every type, busiest first (counts are pushes that were sent or queued)."""
    con.execute("CREATE TABLE IF NOT EXISTS notif_log (ts INTEGER NOT NULL, kind TEXT NOT NULL, title TEXT, result TEXT NOT NULL)")
    now = int(now or time.time())
    modes = settings(con)["types"]
    out = []
    for kind, (label, urgent) in TYPES.items():
        r = con.execute("SELECT sum(ts>=?) w, count(*) m, max(ts) last FROM notif_log WHERE kind=? AND ts>=? AND result IN ('sent','queued')", (now - 7 * 86400, kind, now - 28 * 86400)).fetchone()
        last = con.execute("SELECT title FROM notif_log WHERE kind=? AND result IN ('sent','queued') ORDER BY ts DESC LIMIT 1", (kind,)).fetchone()
        out.append({"kind": kind, "label": label, "urgent": urgent, "mode": modes.get(kind, "now"), "week": r["w"] or 0, "month": r["m"], "last_ts": r["last"] or 0, "last_title": last[0] if last else ""})
    return sorted(out, key=lambda x: (-x["week"], x["label"]))


def suggest(con, now=None):
    """Types to move to the daily digest: not urgent, currently 'push now', and sending a lot. [{kind, label, week}]"""
    return [{"kind": s["kind"], "label": s["label"], "week": s["week"]} for s in stats(con, now) if not s["urgent"] and s["mode"] == "now" and s["week"] >= SUGGEST_WEEK_MIN]


def flush():
    cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    con = db.connect()
    s = settings(con)
    sent = 0
    if not in_quiet(s["quiet"]):
        held = con.execute("SELECT * FROM notif_queue WHERE reason='quiet' ORDER BY id").fetchall()
        if held:
            if len(held) <= 3:
                for r in held:
                    _post(cfg, r["title"], r["message"], r["click"] or None, r["tags"].split(",") if r["tags"] else None)
            else:
                _post(cfg, f"{len(held)} updates while you were away", "\n".join(f"- {r['title']}" for r in held[:8]), None, ["bell"])
            con.execute("DELETE FROM notif_queue WHERE reason='quiet'")
            sent += len(held)
    now = dt.datetime.now(LOCAL)
    today = now.date().isoformat()
    last = con.execute("SELECT v FROM meta WHERE k='notif_digest_day'").fetchone()
    if now.hour >= s["digest_hour"] and (not last or last[0] != today) and not in_quiet(s["quiet"]):
        dig = con.execute("SELECT * FROM notif_queue WHERE reason='digest' ORDER BY id").fetchall()
        if dig:
            _post(cfg, f"Daily update: {len(dig)} item{'s' if len(dig) != 1 else ''}", "\n".join(f"- {r['title']}" for r in dig[:10]), None, ["newspaper"])
            con.execute("DELETE FROM notif_queue WHERE reason='digest'")
            sent += len(dig)
        con.execute("INSERT OR REPLACE INTO meta VALUES('notif_digest_day', ?)", (today,))
    con.commit()
    print(f"notifier: flushed {sent}")


if __name__ == "__main__":
    if "--flush" in sys.argv:
        flush()
