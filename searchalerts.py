#!/usr/bin/env python3
"""Push an ntfy alert when a new story matches one of your saved searches.

  searchalerts.py [--dry]    cron: right after the enrich step
Each saved search remembers the newest item id it has considered (set when you save it), so only stories that
arrive afterwards can alert, each at most once. Max 3 pushes per search and 6 per run; muted sources are skipped.
"""
import sys
import time
import tomllib


import app
import db


def main():
    dry = "--dry" in sys.argv
    cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    topic = cfg.get("ntfy_topic")
    con = db.connect()
    ceiling = con.execute("SELECT COALESCE(MAX(id),0) FROM items WHERE enriched=2").fetchone()[0]
    sent = 0
    for s in con.execute("SELECT id, q, last_id FROM saved_searches").fetchall():
        fq = app.fts_query(s["q"])
        if not fq:
            continue
        rows = con.execute(
            "SELECT i.id, i.title, i.summary, i.url, i.source FROM items i JOIN (SELECT rowid FROM items_fts WHERE items_fts MATCH ?) f "
            "ON f.rowid=i.id WHERE i.id>? AND i.id<=? AND i.enriched=2 AND i.published>? "
            "AND i.source NOT IN (SELECT name FROM sources WHERE tune='muted') ORDER BY i.importance DESC, i.published DESC LIMIT 20",
            (fq, s["last_id"], ceiling, int(time.time()) - 3 * 86400)).fetchall()
        for r in rows[:3]:
            if sent >= 6:
                break
            print(f"match for '{s['q']}': {r['title'][:80]}")
            if dry or not topic:
                continue
            try:
                import notifier
                notifier.send(cfg, "search", f"'{s['q']}': {r['title'][:100]}", (r["summary"] or r["source"])[:300], con, click=r["url"], tags=["bell"])
                sent += 1
            except Exception as ex:
                print(f"ntfy failed: {ex}", file=sys.stderr)
                return   # leave last_id alone so it retries
        if not dry:
            con.execute("UPDATE saved_searches SET last_id=? WHERE id=?", (ceiling, s["id"]))
    con.commit()


if __name__ == "__main__":
    main()
