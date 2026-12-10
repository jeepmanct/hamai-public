#!/usr/bin/env python3
"""Nightly self-test: database integrity, every owner API answers, share links expose only what they should, disk space.

  selftest.py    cron: 03:50 (via jobrun, so a failure shows in the Jobs table and alerts you)
Uses a temporary share link (revoked at the end) and never sends a notification itself.
"""
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

import db
import share

OWNER = "http://127.0.0.1:8765"
HDR = {"Tailscale-User-Login": "selftest"}   # how Tailscale-served requests identify themselves to the owner site
OWNER_APIS = ["stats", "items?days=3&limit=5", "discover", "status", "share", "admin", "notifs", "jobs", "health", "briefing", "today", "start", "policy", "field", "audio", "trends", "glossary", "lesson", "searches", "notes", "widget"]
PUBLIC_OK = ["items?days=3&limit=5", "stats", "status", "briefing", "today", "start", "policy", "field", "audio", "trends", "glossary", "lesson", "follows"]
MUST_BLOCK = ["admin", "share", "discover", "searches", "notifs", "jobs", "add_url", "email_story", "export/saved.json", "pulse", "signal", "learning", "vote", "later", "agent", "health", "shortcut", "notes", "widget", "note", "note/delete", "export/notes.md", "coach", "course", "course/step", "course/delete", "session", "session/done", "levelfb", "recap", "verify", "coverage", "prediction", "history", "self", "self/apply", "self/rollback", "self/exp", "self/improve", "self/cost", "rsi", "session/rate", "phonecheck"]


def get(url, headers=None, method="GET", data=None):
    req = urllib.request.Request(url, headers=headers or {}, method=method, data=data)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception:
        return 0, b""


def _owner_routes():
    """Every /api route app.py serves that is not in share.PUBLIC_API: a share link must get a 404 for each (so a new owner route is covered without editing the list above)."""
    import re
    import share
    src = (db.ROOT / "app.py").read_text()
    names = {m.group(1) for m in re.finditer(r'"/api/([a-z_]+)(?:/[a-z_./]+)?"', src)}
    return sorted(names - share.PUBLIC_API - {"ask", "gold", "reader", "visit"})   # ask: the share server has its own POST /api/ask (rate-limited, tested separately)


def main():
    checks = []

    def check(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:160]})

    con = db.connect()
    check("database integrity", con.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
    free = shutil.disk_usage("/")
    check("SD card space", free.free / free.total > 0.10, f"{100 * free.free / free.total:.0f}% free")
    for api in OWNER_APIS:
        code, body = get(f"{OWNER}/api/{api}", HDR)
        ok = code == 200
        if ok:
            try:
                json.loads(body)
            except ValueError:
                ok = False
        check(f"owner api/{api.split('?')[0]}", ok, code)
    share.add_link("selftest-temp", notify_open=False)
    link = next(l for l in share.links() if l["name"] == "selftest-temp")
    try:
        base = f"http://127.0.0.1:{share.PORT}/hub/s/{link['token']}"
        check("share page", get(base + "/")[0] == 200)
        for api in PUBLIC_OK:
            code, _ = get(f"{base}/api/{api}")
            check(f"share api/{api.split('?')[0]}", code == 200, code)
        for api in sorted(set(MUST_BLOCK) | set(_owner_routes())):
            code, _ = get(f"{base}/api/{api}")
            check(f"share blocks {api}", code == 404, code)
        row = con.execute("SELECT item_id FROM articles LIMIT 1").fetchone()   # a viewer's reading mode must never carry the owner's highlights
        if row:
            code, body = get(base + f"/api/reader?id={row[0]}")
            try:
                notes = json.loads(body).get("notes")
            except (ValueError, AttributeError):
                notes = None
            check("share reader carries no owner notes", code == 200 and notes == [], code)
        code, body = get(base + f"/api/visit?since={int(time.time()) - 3600}")   # a viewer's own "new since": never your read-later count
        try:
            later = json.loads(body).get("later")
        except (ValueError, AttributeError):
            later = None
        check("share visit line has no owner state", code == 200 and later == 0, code)
        code, body = get(base + "/api/gold")   # a viewer's own Rate stories tab: must never carry the owner's or the scorer's scores
        try:
            items = json.loads(body)["items"]
        except (ValueError, KeyError, TypeError):
            items = None
        check("share rate tab hides owner scores", code == 200 and items is not None and all(i.get("score") is None for i in items) and not any("haiku" in i for i in items), code)
        code, _ = get(base + "/api/read", {"Content-Type": "application/json"}, "POST", b'{"ids":[1],"read":true}')
        check("share blocks writes", code == 404, code)
        check("wrong token rejected", get("http://127.0.0.1:%d/hub/s/%s/" % (share.PORT, "x" * 22))[0] == 404)
    finally:
        share.revoke_link(link["id"])
    check("temp link removed", not any(l["name"] == "selftest-temp" for l in share.links()))
    import backup
    for name, ok, detail in backup.verify():
        check(name, ok, detail)
    try:   # unit tests run in their own process (they swap in a throwaway database and a fake LLM: no spend)
        r = subprocess.run([sys.executable, "-W", "ignore", "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-p", "test_*.py"],
                           cwd=db.ROOT, capture_output=True, text=True, timeout=180)
        tail = (r.stderr.strip().splitlines() or [""])[-1]
        check("unit tests", r.returncode == 0, tail if r.returncode == 0 else (r.stderr[-300:] or r.stdout[-300:]))
    except Exception as ex:
        check("unit tests", False, ex)
    bad = [c for c in checks if not c["ok"]]
    con.execute("INSERT OR REPLACE INTO meta VALUES('selftest', ?)", (json.dumps({"ts": int(time.time()), "total": len(checks), "failed": bad}),))
    con.commit()
    print(f"selftest: {len(checks) - len(bad)}/{len(checks)} checks passed" + ("" if not bad else "; FAILED: " + ", ".join(c["name"] for c in bad)))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
