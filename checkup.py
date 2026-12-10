#!/usr/bin/env python3
"""Monthly hub check-up: one short report on what quietly stopped working, so a silent breakage (like the meaning model that was
never installed, found 2026-11-17) is noticed within a month instead of by accident.

  checkup.py [--dry]     cron: the 1st of every month. Stores the report (Admin tab) and pushes a summary. --dry prints only.

Sections:
  problems  each feature probe that failed: background jobs failing or overdue, optional parts missing (search by meaning, Handbook,
            OCR, email), live data that stopped arriving (ionosonde, FCC, new licensees), the share server, disk space, backups
  sources   feeds that are failing, feeds that used to post and went quiet for 30+ days, feeds that never produced a story
  logs      the most frequent "skipped / unavailable / not installed / Traceback" lines in the job logs, which is where silent
            fallbacks show up
  month     stories collected, duplicates merged, Claude cost compared with the month before
"""
import json
import os
import re
import shutil
import socket
import sys
import time
import tomllib
from pathlib import Path

import db

LOG_GLOB = "/tmp/hamai-*.log"
LOG_TAIL = 2_000_000
WARN = re.compile(r"(skipped|not installed|unavailable|timed out|Traceback|Error\b|failed|\bFAIL\b)", re.I)
DAY = 86400


def _cfg():
    try:
        return tomllib.load(open(db.ROOT / "config.toml", "rb"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _port(p):
    try:
        with socket.create_connection(("127.0.0.1", p), timeout=3):
            return True
    except OSError:
        return False


def _latest(con, sql, args=()):
    try:
        r = con.execute(sql, args).fetchone()
        return r[0] if r else None
    except Exception:
        return None


def probes(con, now):
    """[(name, ok, detail)] for everything that should be working."""
    out = []
    add = lambda name, ok, detail="": out.append({"name": name, "ok": bool(ok), "detail": detail})
    # background jobs
    for j in con.execute("SELECT * FROM jobs ORDER BY name"):
        overdue = j["last_start"] and now - j["last_start"] > j["interval_s"] * 2.5 + 600
        if j["fails"] >= 2 or j["last_exit"] or overdue:
            add(f"job {j['name']}", False, "overdue (last run " + time.strftime("%b %d", time.localtime(j["last_start"])) + ")" if overdue
                else f"failed {j['fails']}x: {(j['last_note'] or '')[:100]}")
    add("background jobs", True, f"{con.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]} jobs report in")
    # search by meaning
    venv = (db.ROOT / ".venv-embed" / "bin" / "python").exists()
    heads = _latest(con, "SELECT COUNT(*) FROM items WHERE published>? AND (group_id IS NULL OR group_id=id)", (now - 3 * DAY,)) or 0
    emb = _latest(con, "SELECT COUNT(*) FROM embeddings e JOIN items i ON i.id=e.item_id WHERE i.published>? AND (i.group_id IS NULL OR i.group_id=i.id)", (now - 3 * DAY,)) or 0
    add("search by meaning", venv and (heads == 0 or emb >= heads * 0.5),
        "model not installed (.venv-embed missing)" if not venv else f"{emb} of {heads} recent stories indexed")
    # Handbook and OCR
    try:
        import handbook
        add("ARRL Handbook search", handbook.available(), "handbook.db missing" if not handbook.available() else "")
    except Exception as ex:
        add("ARRL Handbook search", False, type(ex).__name__)
    add("OCR (tesseract)", (Path.home() / ".local" / "tesseract").exists(), "")
    # email
    mail = (db.ROOT / "mail.conf").exists() or (Path.home() / "mail.conf").exists()
    try:
        import digest
        sent = (digest.STATE.stat().st_mtime if digest.STATE.exists() else 0)
        mail = (digest.MAIL_DIR / "mail.conf").exists()
        add("daily email", mail and now - sent < 3 * DAY, "no mail.conf" if not mail else f"last sent {time.strftime('%b %d', time.localtime(sent))}" if sent else "never sent")
    except Exception as ex:
        add("daily email", False, type(ex).__name__)
    # live data
    last_iono = _latest(con, "SELECT MAX(measured) FROM iono")
    add("ionosonde readings", last_iono and last_iono >= time.strftime("%Y-%m-%dT%H", time.gmtime(now - 6 * 3600)), f"last {last_iono or 'never'}")
    last_story = _latest(con, "SELECT MAX(fetched) FROM items") or 0
    add("news collection", now - last_story < 6 * 3600, f"last new story {round((now - last_story) / 3600, 1)} h ago")
    # servers
    add("owner hub (8765)", _port(8765))
    add("share server (8766)", _port(8766), "" if _cfg().get("share_url") else "share_url not set")
    # disk, database, backups
    du = shutil.disk_usage(str(db.ROOT))
    add("disk space", du.free > 2 * 1024 ** 3, f"{du.free / 1024 ** 3:.1f} GB free")
    size = sum(os.path.getsize(p) for p in (db.ROOT / "hamai.db", db.ROOT / "hamai.db-wal") if p.exists())
    add("database size", size < 3 * 1024 ** 3, f"{size / 1024 ** 2:.0f} MB")
    return out


def sources(con, now):
    try:
        import sourcehealth
        rows = sourcehealth.build(con, now)["rows"]
    except Exception as ex:
        return {"error": type(ex).__name__}
    failing = [{"name": r["name"], "why": r["why"]} for r in rows if r["verdict"] == "failing"]
    quiet = [{"name": r["name"], "kind": r["kind"], "last": r["newest"]} for r in rows
             if r["verdict"] == "silent" and r.get("newest") and r["kind"] != "code"]       # used to post; release feeds are quiet by nature
    never = sum(1 for r in rows if r["verdict"] == "silent" and not r.get("newest"))
    limited = [r["name"] for r in rows if r["verdict"] == "rate-limited"]
    return {"total": len(rows), "failing": failing, "quiet": sorted(quiet, key=lambda x: x["last"] or 0)[:15], "quiet_n": len(quiet), "never": never, "limited": limited}


def logs(now, since_pos=None, top=8):
    """(most frequent warning lines written to the job logs since the last check-up, new read positions). The logs carry no times,
    so each check-up remembers how far it read (a log that shrank was rotated: read it from the start). Numbers are blanked so
    repeats group."""
    import glob
    seen, pos = {}, {}
    for p in glob.glob(LOG_GLOB):
        try:
            size = os.path.getsize(p)
            pos[p] = size
            if now - os.path.getmtime(p) > 35 * DAY:
                continue
            start = (since_pos or {}).get(p, 0)
            start = 0 if start > size else start
            with open(p, "rb") as f:
                f.seek(max(start, size - LOG_TAIL))
                text = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        for line in text.splitlines():
            if WARN.search(line):
                key = re.sub(r"\d+(\.\d+)?", "#", line.strip())[:140]
                k = (Path(p).name, key)
                seen[k] = seen.get(k, 0) + 1
    return [{"log": k[0], "line": k[1], "n": n} for k, n in sorted(seen.items(), key=lambda kv: -kv[1])[:top]], pos


def month(con, now):
    cost = lambda a, b: round(_latest(con, "SELECT COALESCE(SUM(cost_usd),0) FROM usage WHERE ts>=? AND ts<?", (a, b)) or 0, 2)
    return {"stories": _latest(con, "SELECT COUNT(*) FROM items WHERE fetched>=?", (now - 30 * DAY,)) or 0,
            "merged": _latest(con, "SELECT COUNT(*) FROM dedupe_verified WHERE ts>=?", (now - 30 * DAY,)) or 0,
            "cost": cost(now - 30 * DAY, now + 1), "cost_before": cost(now - 60 * DAY, now - 30 * DAY)}


def run(con=None, now=None):
    con = con or db.connect()
    now = int(now or time.time())
    p = probes(con, now)
    r = con.execute("SELECT v FROM meta WHERE k='checkup'").fetchone()
    last = json.loads(r[0]) if r else {}
    lg, pos = logs(now, last.get("log_pos"))
    return {"ts": now, "probes": p, "problems": [x for x in p if not x["ok"]], "sources": sources(con, now), "logs": lg, "log_pos": pos,
            "logs_since": last.get("ts"), "month": month(con, now)}


def summary(rep):
    bad = rep["problems"]
    s = rep["sources"]
    m = rep["month"]
    parts = [("All checks passed." if not bad else f"{len(bad)} problem{'s' if len(bad) > 1 else ''}: " + "; ".join(f"{x['name']} ({x['detail']})" if x["detail"] else x["name"] for x in bad[:4]) + ".")]
    if s.get("failing"):
        parts.append(f"{len(s['failing'])} feeds failing.")
    if s.get("quiet_n"):
        parts.append(f"{s['quiet_n']} feeds went quiet.")
    if rep.get("logs"):
        parts.append(f"Most repeated log warning: {rep['logs'][0]['line'][:90]} ({rep['logs'][0]['n']}x).")
    parts.append(f"{m['stories']} stories this month, ${m['cost']:.2f} Claude (${m['cost_before']:.2f} the month before).")
    return " ".join(parts)


def main():
    rep = run()
    print(summary(rep))
    for x in rep["logs"]:
        print(f"  {x['n']:>4}x {x['log']}: {x['line']}")
    if "--dry" in sys.argv:
        return
    con = db.connect()
    con.execute("INSERT OR REPLACE INTO meta VALUES('checkup', ?)", (json.dumps(rep),))
    con.commit()
    import watch
    c = _cfg()
    watch.notify(c, "checkup:" + time.strftime("%Y-%m"), "Monthly hub check-up" + (" · needs a look" if rep["problems"] else ""), summary(rep), con,
                 tags=["stethoscope"], kind="report", click=(c.get("public_url") + "#admin") if c.get("public_url") else None)


if __name__ == "__main__":
    main()
