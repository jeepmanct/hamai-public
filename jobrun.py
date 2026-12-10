#!/usr/bin/env python3
"""Run one hub job and record how it went, so the Admin tab and the watcher can see jobs that fail or stop running.

  jobrun.py NAME EXPECTED_INTERVAL_SECONDS script.py [args...]
Output passes straight through (cron's >> log redirect still works) and the script's exit code is returned, so `&&` chains
behave as before. A job counts as overdue after 2.5x its expected interval plus 10 minutes (see watch.py).
"""
import os
import sqlite3
import subprocess
import sys
import time

import db

DB_WAIT_SECS = 180   # cron jobs may wait this long for the database lock (the web app keeps the short default), so a busy minute does not kill a job
TRIES, PAUSE = 6, 5


def retry(fn, tries=TRIES, pause=PAUSE):
    """Run fn(); if the database is locked wait and try again. Returns True when it worked, False if it never did (bookkeeping must never stop a job)."""
    for n in range(tries):
        try:
            fn()
            return True
        except sqlite3.OperationalError as ex:
            if "locked" not in str(ex) and "busy" not in str(ex):
                raise
            db.lock_event("jobrun:" + (sys.argv[1] if len(sys.argv) > 1 else "?"))
            time.sleep(pause)
    return False


def record_start(name, interval):
    def go():
        con = db.connect()
        try:
            now = int(time.time())
            con.execute("INSERT INTO jobs(name, interval_s, last_start, runs) VALUES(?,?,?,0) ON CONFLICT(name) DO UPDATE SET interval_s=excluded.interval_s, last_start=?",
                        (name, int(interval), now, now))
            con.commit()
        finally:
            con.close()   # don't hold the database while the job runs
    return retry(go)


def record_end(name, code, note):
    def go():
        con = db.connect()
        try:
            con.execute("UPDATE jobs SET last_end=?, last_exit=?, last_note=?, runs=runs+1, fails=CASE WHEN ?=0 THEN 0 ELSE fails+1 END WHERE name=?",
                        (int(time.time()), code, note, code, name))
            con.commit()
        finally:
            con.close()
    return retry(go)


def main():
    name, interval, script, *args = sys.argv[1:]
    if not record_start(name, interval):
        print(f"jobrun: could not record the start of {name} (database locked); running it anyway", file=sys.stderr)
    p = subprocess.run([sys.executable, str(db.ROOT / script), *args], cwd=db.ROOT, capture_output=True, text=True,
                       env={**os.environ, "HAMAI_DB_WAIT": str(DB_WAIT_SECS)})
    sys.stdout.write(p.stdout)
    sys.stderr.write(p.stderr)
    lines = [l for l in (p.stdout + p.stderr).splitlines() if l.strip()]
    note = (lines[-1] if lines else "")[:200]
    if not record_end(name, p.returncode, note):
        print(f"jobrun: could not record the result of {name} (database locked)", file=sys.stderr)
    sys.exit(p.returncode)


if __name__ == "__main__":
    main()
