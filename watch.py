#!/usr/bin/env python3
"""Push an ntfy warning when the hub itself needs attention. Each condition alerts once until it clears.

  watch.py      cron: every 30 min
Conditions: a source failing 6+ runs in a row, nothing collected for 3 h, API spend at 80%/100% of budget,
or a catalog change (price/model/context) found by the monthly refresh.
"""
import time
import tomllib
from pathlib import Path

import requests

import db
import llm


KIND_BY_KEY = (("disc-report:", "report"), ("tune:", "report"), ("disc:", "discovery"), ("open:", "open"), ("sug:", "suggest"), ("exp:", "expiry"), ("status:", "status"))


def notify(cfg, key, title, message, con, tags=None, kind=None, click=None):
    """Send each alert key once (until cleared). Goes through notifier.py, so quiet hours / per-type settings apply."""
    import notifier
    kind = kind or next((k for p, k in KIND_BY_KEY if key.startswith(p)), "system")
    if con.execute("SELECT 1 FROM meta WHERE k=?", (key,)).fetchone():
        return
    if not cfg.get("ntfy_topic"):
        return
    try:
        res = notifier.send(cfg, kind, title, message, con, click=click, tags=tags or ["warning"])
        con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, str(int(time.time()))))   # queued/off count as handled
        con.commit()
        print("alerted:" if res == "sent" else f"{res}:", title)
    except Exception as ex:
        if "locked" in str(ex):
            db.lock_event("watch-notify")
        print(f"ntfy failed: {ex}")


def clear(con, prefix, active):
    """Forget alert keys for conditions that are no longer true so they can alert again later."""
    for (k,) in con.execute("SELECT k FROM meta WHERE k LIKE ?", (prefix + "%",)).fetchall():
        if k not in active:
            con.execute("DELETE FROM meta WHERE k=?", (k,))
    con.commit()


def main():
    cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    con = db.connect()
    now = int(time.time())
    active = set()
    for r in con.execute("SELECT name, fails, last_error FROM sources WHERE fails>=6"):
        k = "watch:src:" + r["name"]
        active.add(k)
        # no push for a failing source (still shown in Admin and Health); it was mostly transient blips
    clear(con, "watch:src:", active)
    last = con.execute("SELECT v FROM meta WHERE k='last_collect'").fetchone()
    stale = last and now - int(last[0]) > 3 * 3600
    if stale:
        notify(cfg, "watch:stale", "Hub: collector stalled", "No collection run completed in the last 3 hours.", con)
    else:
        con.execute("DELETE FROM meta WHERE k='watch:stale'")
    try:   # a share link ends within 3 days: one push per link and end date, so extending it (a new date) can warn again later
        import share
        for l in share.links():
            left = (l.get("expires") or 0) - now
            if 0 < left <= 3 * 86400:
                days = max(1, round(left / 86400))
                notify(cfg, f"exp:{l['id']}:{l['expires']}", f"{l['name']}'s link ends in {days} day{'s' if days != 1 else ''}",
                       "Open the Sharing tab and press Extend to keep it working.", con, tags=["hourglass"])
    except Exception as ex:
        print(f"watch: expiry check failed: {ex!r}")
    budget = cfg.get("monthly_budget_usd")
    if budget:
        spent = con.execute("SELECT COALESCE(sum(cost_usd),0) FROM usage WHERE ts>=?", (llm.month_start(),)).fetchone()[0]
        ym = time.strftime("%Y-%m")
        day = int(time.strftime("%d"))
        days_in_month = __import__("calendar").monthrange(int(time.strftime("%Y")), int(time.strftime("%m")))[1]
        if day >= 5 and spent / day * days_in_month > budget * 1.1:
            notify(cfg, f"watch:forecast:{ym}", "Hub: on pace to exceed the API budget",
                   f"${spent:.2f} spent in {day} days; that pace is about ${spent / day * days_in_month:.2f} for the month against a ${budget} budget.", con)
        for pct in (50, 80, 100):
            if spent >= budget * pct / 100:
                notify(cfg, f"watch:budget:{ym}:{pct}", f"Hub: API budget {pct}%",
                       f"${spent:.2f} of ${budget} spent this month.", con)
    # jobs that failed twice in a row or stopped running (from jobrun.py's records)
    for j in con.execute("SELECT * FROM jobs").fetchall():
        key = f"watch:job:{j['name']}"
        stale = j["last_start"] and now - j["last_start"] > j["interval_s"] * 2.5 + 600
        if j["fails"] >= 2 or stale:
            active.add(key)
            why = f"failed {j['fails']} runs in a row: {j['last_note']}" if j["fails"] >= 2 else \
                f"has not run for {(now - j['last_start']) // 3600} h (expected every {max(1, j['interval_s'] // 60)} min)"
            notify(cfg, key, f"Hub job '{j['name']}' needs attention", why, con)
        else:
            con.execute("DELETE FROM meta WHERE k=?", (key,))
    # public share path + off-disk backup health (each alerts once until it recovers)
    share_url = str(cfg.get("share_url", "")).rstrip("/")
    if share_url:
        for key, url, label in (("watch:share-local", "http://127.0.0.1:8766/hub/healthz", "share server"),
                                ("watch:share-public", share_url + "/healthz", "public share link")):
            try:
                ok = requests.get(url, timeout=20).text.strip() == "ok"
            except Exception:
                ok = False
            if ok:
                con.execute("DELETE FROM meta WHERE k=?", (key,))
            else:
                active.add(key)
                notify(cfg, key, f"Hub: {label} is down",
                       "Shared links won't open for other people. " + ("Check the app." if "local" in key else
                       "Is the Tailscale Funnel /hub path still set? (tailscale funnel status)"), con)
    od = db.offdisk()
    last_off = (od[0] / ".last-ok") if od else Path("/nonexistent/.last-ok")
    if last_off.exists() and now - int(last_off.read_text() or 0) > 3 * 86400:
        notify(cfg, "watch:offdisk", "Hub: off-disk backup is stale", "No backup copy to the data disk in over 3 days.", con)
    elif last_off.exists():
        con.execute("DELETE FROM meta WHERE k='watch:offdisk'")
    con.commit()


if __name__ == "__main__":
    main()
