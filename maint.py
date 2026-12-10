#!/usr/bin/env python3
"""Weekly upkeep: trim logs, prune stale rows, vacuum, and warn (ntfy) before the SD card or database gets big.

  maint.py    cron: Sundays 04:00
"""
import glob
import os
import shutil
import sqlite3
import time
import tomllib

import db
import watch

LOG_MAX = 2_000_000
LOG_KEEP = 500_000


def trim_logs():
    n = 0
    for f in glob.glob("/tmp/hamai-*.log"):
        try:
            if os.path.getsize(f) > LOG_MAX:
                with open(f, "rb") as fh:
                    fh.seek(-LOG_KEEP, 2)
                    tail = fh.read()
                with open(f, "wb") as fh:   # same inode, so cron's >> appends keep working
                    fh.write(tail[tail.find(b"\n") + 1:])
                n += 1
        except OSError:
            pass
    return n


def main():
    cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    con = db.connect()
    logs = trim_logs()
    cut_day = time.strftime("%Y-%m-%d", time.localtime(time.time() - 180 * 86400))
    d1 = con.execute("DELETE FROM clicks WHERE day<?", (cut_day,)).rowcount
    d2 = con.execute("DELETE FROM discoveries WHERE status='dismissed' AND ts<?", (int(time.time()) - 90 * 86400,)).rowcount
    d4 = con.execute("DELETE FROM digests WHERE ts<?", (int(time.time()) - 180 * 86400,)).rowcount
    con.commit()
    last_vac = con.execute("SELECT v FROM meta WHERE k='vacuumed'").fetchone()
    if not last_vac or time.time() - int(last_vac[0]) > 30 * 86400:
        con.execute("INSERT OR REPLACE INTO meta VALUES('vacuumed', ?)", (str(int(time.time())),))
        con.commit()
        con.close()
        c2 = sqlite3.connect(db.DB, timeout=60)
        c2.execute("VACUUM")
        c2.close()
        con = db.connect()
        vac = "vacuumed"
    else:
        vac = "no vacuum"
    mb = db.DB.stat().st_size / 1e6
    free = shutil.disk_usage("/")
    pct_free = 100 * free.free / free.total
    print(f"maint: db {mb:.0f} MB, SD {pct_free:.0f}% free, logs trimmed {logs}, pruned {d1}+{d2}+{d4} rows, {vac}")
    limit_mb = int(cfg.get("db_alert_mb", 800))   # 120 days of stories settles around 400-500 MB now that old search vectors are dropped
    if mb > limit_mb:
        watch.notify(cfg, f"maint:db:{time.strftime('%Y-%m')}", "Hub: database is large", f"{mb:.0f} MB (alert at {limit_mb}). Consider lowering the 120-day retention.", con)
    if pct_free < 15:
        watch.notify(cfg, f"maint:disk:{time.strftime('%Y-%m')}", "Hub: SD card getting full", f"Only {pct_free:.0f}% free on the root disk.", con)


if __name__ == "__main__":
    main()
