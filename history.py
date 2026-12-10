#!/usr/bin/env python3
"""History: stories you opened from the hub, newest first, searchable ("what was that article about X?").

Opens come from the reading signals (signals.py); the time you spent away reading comes from the dwell events. Search is keyword first and
falls back to meaning when the words find nothing. Owner only.
"""
import re
import time

import coach
import signals


def _fts(text):
    words = re.findall(r"[\w.+\-]+", text.lower())[:8]
    return " ".join('"' + w.replace('"', "") + '"' for w in words) if words else None


def history(con, q="", days=90, limit=200, now=None):
    signals.ensure(con)
    coach.ensure(con)
    now = now or int(time.time())
    since = now - max(1, min(int(days), 730)) * 86400
    rows = con.execute(
        "SELECT i.id,i.title,i.url,i.source,i.published,i.level,i.importance,i.saved,i.tags, o.last, o.opens, COALESCE(d.secs,0) secs, "
        "(SELECT count(*) FROM notes n WHERE n.item_id=i.id) notes, f.val lfb FROM "
        "(SELECT item_id, max(ts) last, count(*) opens FROM signals WHERE kind='open' AND ts>=? GROUP BY item_id) o "
        "JOIN items i ON i.id=o.item_id "
        "LEFT JOIN (SELECT item_id, sum(val) secs FROM signals WHERE kind='dwell' AND ts>=? GROUP BY item_id) d ON d.item_id=i.id "
        "LEFT JOIN level_fb f ON f.item_id=i.id ORDER BY o.last DESC", (since, since)).fetchall()
    mode = "all"
    q = (q or "").strip()
    if q:
        ids = [r["id"] for r in rows]
        fq = _fts(q)
        hits = set()
        if fq and ids:
            try:
                hits = {r[0] for r in con.execute("SELECT rowid FROM items_fts WHERE items_fts MATCH ?", (fq,))} & set(ids)
            except Exception:
                hits = set()
        mode = "words"
        if not hits and ids:   # nothing matched the words: try by meaning (needs the embedding worker; harmless if it is unavailable)
            try:
                import semantic
                hits = {i for i, _ in semantic.rank(con, q, ids, 60)}
                mode = "meaning"
            except Exception:
                hits = set()
        rows = [r for r in rows if r["id"] in hits]
    out = [{"id": r["id"], "title": r["title"], "url": r["url"], "source": r["source"], "published": r["published"], "level": r["level"] or 0,
            "importance": r["importance"] or 0, "saved": bool(r["saved"]), "last": r["last"], "opens": r["opens"], "minutes": round(r["secs"] / 60),
            "notes": r["notes"], "lfb": r["lfb"] or ""} for r in rows[:max(1, min(int(limit), 500))]]
    return {"items": out, "mode": mode, "total": len(rows), "since": since}
