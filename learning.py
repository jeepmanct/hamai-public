#!/usr/bin/env python3
"""The Learning tab: is the tool getting better at finding and ranking what matters to you, and what has it changed by itself?

  learning.py             print today's metrics and snapshot them (also done daily from enrich.py)

Metrics (each reported with its latest value and a daily history, kept in `learning_log`):
  open_rate      NORTH STAR. Of the stories rated 4-5 that were on your screen, the share you opened (14 days).   needs signals.py data
  read_rate      Of the stories you opened, the share you stayed away from for 30 s+ (read, not bounced).
  scorer_miss    Average stars the scorer is off from your answer-key ratings (lower is better), and the share within one star.
  taste_auc      How well the local taste model predicts what you like on stories it never trained on (0.5 = coin flip).
  override_rate  How often you reversed a triage decision in the last 60 days (lower is better).
  accept_quality Of the accepted sources that have had time to prove themselves, the share that turned out good (outcomes.py).
Also: volume of signal collected, finder accept rates, copy-cat and scoop sources, pending proposals, and a log of what the tool changed on its own.
"""
import json
import time

import db

LOG_SCHEMA = "CREATE TABLE IF NOT EXISTS learning_log (day TEXT NOT NULL, metric TEXT NOT NULL, value REAL, n INTEGER DEFAULT 0, PRIMARY KEY (day, metric));"
OPEN_MIN_SHOWN = 20


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def metrics(con, now=None):
    """{name: {'value', 'n', 'label', 'better': 'up'|'down', 'note'}}; value is None while there is not enough data."""
    now = now or int(time.time())
    out = {}
    # --- north star: open rate of what the hub put in front of you
    shown = {r[0] for r in con.execute("SELECT item_id FROM signals WHERE kind='shown' AND ts>=?", (now - 14 * 86400,))} if _has(con, "signals") else set()
    big = [i for i in shown if (con.execute("SELECT importance FROM items WHERE id=?", (i,)).fetchone() or [0])[0] >= 4]
    opened = {r[0] for r in con.execute("SELECT item_id FROM signals WHERE kind='open' AND ts>=?", (now - 14 * 86400,))} if _has(con, "signals") else set()
    hit = len([i for i in big if i in opened])
    out["open_rate"] = {"value": hit / len(big) if len(big) >= OPEN_MIN_SHOWN else None, "n": len(big), "better": "up",
                        "label": "Open rate of 4-5 star stories you saw",
                        "note": f"{hit} of {len(big)} opened (14 days)" if len(big) >= OPEN_MIN_SHOWN else f"collecting: {len(big)} big stories seen so far (need {OPEN_MIN_SHOWN})"}
    opens = con.execute("SELECT count(DISTINCT item_id) FROM signals WHERE kind='open' AND ts>=?", (now - 14 * 86400,)).fetchone()[0] if _has(con, "signals") else 0
    read = con.execute("SELECT count(DISTINCT item_id) FROM signals WHERE kind='dwell' AND val>=30 AND ts>=?", (now - 14 * 86400,)).fetchone()[0] if _has(con, "signals") else 0
    out["read_rate"] = {"value": read / opens if opens >= 10 else None, "n": opens, "better": "up", "label": "Opened stories you actually read",
                        "note": f"{read} of {opens} stayed 30 s+" if opens >= 10 else f"collecting: {opens} opens so far (need 10)"}
    # --- scorer vs your answer key
    rows = con.execute("SELECT g.score mine, i.importance imp FROM gold g JOIN items i ON i.id=g.item_id WHERE g.score>=1 AND g.pick IS NULL AND i.importance>0").fetchall() if _has(con, "gold") else []
    if len(rows) >= 20:
        miss = sum(abs(r["mine"] - r["imp"]) for r in rows) / len(rows)
        w1 = sum(abs(r["mine"] - r["imp"]) <= 1 for r in rows) / len(rows)
        out["scorer_miss"] = {"value": miss, "n": len(rows), "better": "down", "label": "Scorer's average miss (stars)", "note": f"{w1:.0%} within one star, on {len(rows)} stories you rated"}
    else:
        out["scorer_miss"] = {"value": None, "n": len(rows), "better": "down", "label": "Scorer's average miss (stars)", "note": f"{len(rows)} ratings so far (need 20)"}
    # --- taste model
    import taste
    st = _safe(taste.state)
    out["taste_auc"] = {"value": st["auc"] if st else None, "n": (st["n_pos"] + st["n_neg"]) if st else 0, "better": "up", "label": "Taste model accuracy (AUC)",
                        "note": (f"{st['status']}; {st['n_pos']} liked / {st['n_neg']} disliked examples" if st else "not trained yet")}
    # --- triage overrides
    import triage
    n, ov = _safe(lambda: triage.override_stats(con, now - 60 * 86400), (0, 0))
    out["override_rate"] = {"value": ov / n if n >= 10 else None, "n": n, "better": "down", "label": "Triage decisions you reversed",
                            "note": f"{ov} of {n} (60 days)" if n >= 10 else f"{n} decisions so far (need 10)"}
    # --- accepted-source quality
    import outcomes
    counts, _ = _safe(lambda: outcomes.summary(con), ({}, []))
    judged = counts.get("good", 0) + counts.get("ok", 0) + counts.get("poor", 0)
    out["accept_quality"] = {"value": counts.get("good", 0) / judged if judged >= 5 else None, "n": judged, "better": "up", "label": "Accepted sources that proved good",
                             "note": ", ".join(f"{v} {k}" for k, v in sorted(counts.items())) or "nothing accepted yet"}
    return out


def _has(con, table):
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def snapshot(con, now=None):
    """Store today's metric values (one row per metric per day) so the tab can draw trends. Idempotent within a day."""
    now = now or int(time.time())
    con.executescript(LOG_SCHEMA)
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    for k, m in metrics(con, now).items():
        if m["value"] is not None:
            con.execute("INSERT OR REPLACE INTO learning_log VALUES(?,?,?,?)", (day, k, float(m["value"]), int(m["n"] or 0)))
    con.commit()


def series(con, days=90):
    con.executescript(LOG_SCHEMA)
    out = {}
    for r in con.execute("SELECT day, metric, value FROM learning_log WHERE day>=? ORDER BY day", (time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400)),)):
        out.setdefault(r["metric"], []).append([r["day"], round(r["value"], 4)])
    return out


def changes(con, limit=40):
    """What the tool changed or proposed on its own, newest first: [{'ts', 'kind', 'text'}]."""
    out = []

    def hist(path, kind, fmt):
        try:
            for l in path.read_text().splitlines():
                h = json.loads(l)
                out.append({"ts": h["ts"], "kind": kind, "text": fmt(h)})
        except (OSError, ValueError, KeyError):
            pass
    hist(db.ROOT / "triage-rules-history.jsonl", "triage rules",
         lambda h: ("Rolled back: " + h.get("why", "")) if h.get("reverted") else (("Rewrote the rules" if h.get("applied") else "Proposed a rules rewrite (not applied)") + f" ({h.get('gate', '')})"))
    hist(db.ROOT / "rubric-history.jsonl", "rubric",
         lambda h: ("Rolled back the rubric: " + h.get("why", "")) if h.get("reverted") else (("Rewrote the rubric" if h.get("applied") else "Proposed a rubric rewrite (not applied)") + f" ({h.get('gate', '')})"))
    for r in con.execute("SELECT kind, name, ts, verdict, detail FROM outcomes WHERE acted=1") if _has(con, "outcomes") else []:
        out.append({"ts": r["ts"], "kind": "source", "text": f"Muted {r['name']}: {r['detail']}"})
    for r in con.execute("SELECT id, ts, decision, why FROM triage_decisions ORDER BY ts DESC LIMIT 12") if _has(con, "triage_decisions") else []:
        nm = (con.execute("SELECT name FROM discoveries WHERE id=?", (r["id"],)).fetchone() or ["#" + str(r["id"])])[0]
        out.append({"ts": r["ts"], "kind": "triage", "text": f"{r['decision'].capitalize()}ed {nm[:50]}" if r["decision"] in ("accept", "dismiss") else f"Explored: left {nm[:50]} for you"})
    try:
        for p in (db.ROOT / "proposals").glob("*.patch"):
            out.append({"ts": int(p.stat().st_mtime), "kind": "code", "text": f"Proposed code fix {p.name} (apply with git apply)"})
    except OSError:
        pass
    out.sort(key=lambda x: -x["ts"])
    return out[:limit]


def pending(con):
    """Things waiting for you: proposals the gates held back, throttled finders, copy-cat sources."""
    out = []
    for path, text in ((db.ROOT / "rubric-proposed.txt", "A rubric rewrite is waiting (did not beat the current one): rubric-proposed.txt"),
                       (db.ROOT / "triage-rules.proposed.md", "A triage-rules rewrite is waiting (not enough evidence to apply): triage-rules.proposed.md")):
        if path.exists():
            out.append(text)
    n = len(list((db.ROOT / "proposals").glob("*.patch"))) if (db.ROOT / "proposals").exists() else 0
    if n:
        out.append(f"{n} proposed code fix(es) in proposals/ (git apply to use)")
    return out


def api(con=None):
    con = con or db.connect()
    now = int(time.time())
    m = metrics(con, now)
    import finder_roi
    import leadtime
    import outcomes
    outcomes.ensure(con)
    lt = _safe(lambda: leadtime.run(con, now=now), {"redundant": [], "scoops": [], "table": {}})
    sig = {"ratings": con.execute("SELECT count(*) FROM gold WHERE score IS NOT NULL AND score!=0").fetchone()[0],
           "thumbs": con.execute("SELECT count(*) FROM feedback").fetchone()[0],
           "discover_clicks": con.execute("SELECT count(*) FROM discover_feedback").fetchone()[0] if _has(con, "discover_feedback") else 0,
           "opens": con.execute("SELECT count(*) FROM signals WHERE kind='open'").fetchone()[0] if _has(con, "signals") else 0,
           "shown": con.execute("SELECT count(*) FROM signals WHERE kind='shown'").fetchone()[0] if _has(con, "signals") else 0}
    th = _safe(lambda: finder_roi.throttled_set(con, now), set())
    finders = [{"kind": k, "finder": f, "found": d["found"], "accepted": d["accepted"], "dismissed": d["dismissed"], "on_trial": d.get("on_trial", 0), "rate": d["rate"], "throttled": (k, f) in th}
               for (k, f), d in sorted(finder_roi.stats(con, now).items(), key=lambda x: -x[1]["found"])]
    verdicts = [dict(r) for r in con.execute("SELECT kind, name, verdict, detail, acted FROM outcomes ORDER BY verdict, name")]
    import audience
    return {"metrics": m, "series": series(con), "signals": sig, "audience": _safe(lambda: audience.interest(con), {"opens": 0, "stories": 0, "categories": [], "tags": []}), "finders": finders, "outcomes": verdicts,
            "copycats": [{"source": s, "why": w, "muted": mu} for s, w, mu in lt["redundant"]], "scoops": [{"source": s, "n": n} for s, n in lt["scoops"][:8]],
            "changes": changes(con), "pending": pending(con)}


def main():
    con = db.connect()
    snapshot(con)
    for k, m in metrics(con).items():
        v = "-" if m["value"] is None else f"{m['value']:.2f}"
        print(f"{m['label']:40} {v:>6}   {m['note']}")


if __name__ == "__main__":
    main()
