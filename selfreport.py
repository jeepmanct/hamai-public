#!/usr/bin/env python3
"""Weekly self-report and AI spend per feature.

cost(con)              this month's AI spend grouped by the feature that caused it, against the monthly budget, with a month-end projection
report(con)            what the learning loops did this week, as short lines: the scorer check, prompt gates, labels, experiments, maintainer, spend, RSI claims
ensure_weekly(con)     Sunday evening, once per ISO week: push the report (kind 'report') and keep it for the Self tab; the Sunday email carries it too
"""
import calendar
import json
import time

import db
import llm

FEATURE_OF = (   # llm usage `purpose` prefix -> feature (first match wins)
    ("enrich", "Story scoring and summaries"), ("glossary", "Glossary"), ("prereq", "Glossary"), ("jargon", "Glossary"),
    ("status", "Service status"), 
    ("discover", "Discovery"), ("triage", "Discovery"), ("addsource", "Discovery"), ("repair", "Discovery"), ("tasteeval", "Scorer tuning"),
    ("rubric", "Scorer tuning"), ("scoreeval", "Scorer tuning"), ("dedupe", "Duplicate grouping"), ("verify", "Verify this"), ("coverage", "Compare coverage"), ("predictions", "Predictions"), ("course", "Courses"), ("selfimprove", "Self-rewriting prompts"),
    ("maintainer", "Maintainer"), ("whatsnew", "Briefings and summaries"), ("takeaways", "Briefings and summaries"), ("audio", "Briefings and summaries"),
    ("briefing", "Briefings and summaries"), ("lesson", "Learning"), ("topic", "Learning"), ("explain", "Learning"), ("ask", "Ask"), ("agent", "Ask"),
    ("level", "Reading levels"),
)


def feature_of(purpose):
    p = (purpose or "").lower()
    return next((f for k, f in FEATURE_OF if p.startswith(k)), "Other")


def _budget():
    try:
        import tomllib
        return tomllib.load(open(db.ROOT / "config.toml", "rb")).get("monthly_budget_usd")
    except Exception:
        return None


def cost(con, now=None, budget="config"):
    now = now or time.time()
    t = time.localtime(now)
    start = int(time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, -1)))
    rows = con.execute("SELECT purpose, count(*) n, COALESCE(sum(cost_usd),0) usd FROM usage WHERE ts>=? GROUP BY purpose", (start,)).fetchall()
    by, total = {}, 0.0
    for r in rows:
        f = by.setdefault(feature_of(r["purpose"]), {"feature": feature_of(r["purpose"]), "cost": 0.0, "calls": 0})
        f["cost"] += r["usd"]
        f["calls"] += r["n"]
        total += r["usd"]
    week = con.execute("SELECT COALESCE(sum(cost_usd),0) FROM usage WHERE ts>=?", (int(now) - 7 * 86400,)).fetchone()[0]
    days = max(1.0, (now - start) / 86400)
    dim = calendar.monthrange(t.tm_year, t.tm_mon)[1]
    budget = _budget() if budget == "config" else budget
    feats = sorted(by.values(), key=lambda f: -f["cost"])
    for f in feats:
        f["cost"] = round(f["cost"], 3)
        f["pct"] = round(100 * f["cost"] / total) if total else 0
    return {"total": round(total, 2), "budget": budget, "pct_budget": round(100 * total / budget) if budget else None, "week": round(week, 2),
            "projected": round(total / days * dim, 2), "features": feats}


def report(con, now=None):
    now = int(now or time.time())
    since = now - 7 * 86400
    lines = []
    import selfgrade
    trend = selfgrade.snapshot(con, now)
    if trend:
        last = trend[-1]
        prev = trend[-2] if len(trend) > 1 else None
        lines.append(f"Scorer vs the world: rank correlation {last['rho']}" + (f" ({last['rho'] - prev['rho']:+.2f} vs last week)" if prev and last["rho"] is not None and prev["rho"] is not None else "") + f" over {last['n']} stories.")
    import selfimprove
    for g in selfimprove.status(con, now=now):
        if g.get("own_gate"):
            continue
        h = [x for x in selfimprove.history(g["name"], 5) if x.get("ts", 0) >= since]
        if h:
            lines.append(f"Prompt '{g['name']}': " + ", ".join(sorted({x['status'] for x in h})) + (f" ({h[-1].get('why')})" if h[-1].get("why") else "") + ".")
        else:
            lines.append(f"Prompt '{g['name']}': waiting for labels ({g['labels']} of {g['need']})." if g["labels"] < g["need"] else f"Prompt '{g['name']}': {g['labels']} labels, nothing changed.")
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='gold'").fetchone():
        n_gold = con.execute("SELECT count(*) FROM gold WHERE score IS NOT NULL").fetchone()[0]
        n_lvl = con.execute("SELECT count(*) FROM level_gold").fetchone()[0] if con.execute("SELECT 1 FROM sqlite_master WHERE name='level_gold'").fetchone() else 0
        lines.append(f"Your answer keys: {n_gold} story scores, {n_lvl} reading levels.")
    import experiments
    for r in experiments.results(con):
        if r["lead"]:
            lines.append(f"Experiment {r['exp'].replace('_', ' ')}: '{r['lead']}' is ahead.")
    import maintainer
    new = [p for p in maintainer.proposals() if p["state"] == "ready"]
    if new:
        lines.append(f"Maintainer: {len(new)} proposed change{'s' if len(new) != 1 else ''} waiting for you in the Self tab.")
    try:
        import ledger
        ls = ledger.summary(con, now)
        if ls["total"]:
            lines.append(f"Change ledger, last 30 days: {ls['total']} self-made changes, {ls['better']} helped, {ls['worse']} made things worse"
                         + (f" ({ls['reverted']} undone automatically)" if ls["reverted"] else "") + f", {ls['pending']} still being measured.")
    except Exception:
        pass
    try:
        import retire
        rs = retire.summary(con, 30, now)
        if rs["n"]:
            lines.append(f"Stopped collecting {rs['n']} source{'s' if rs['n'] != 1 else ''} in the last 30 days: {', '.join(rs['names'][:5])}.")
    except Exception:
        pass
    try:
        import costcheck
        for f, r in costcheck.state(con)["results"].items():
            if r.get("recommend") and costcheck.chosen(f) != r["recommend"]:
                lines.append(f"Cost check: '{r['recommend']}' for {f} looks as good as today's setting and cheaper, see the Self tab.")
    except Exception:
        pass
    try:
        import predictions
        left = predictions.review_left(con)
        if left >= 3:
            lines.append(f"{left} extracted forecasts are waiting for a yes/no in the Predictions tab (a minute); they are the labels the forecast finder needs to improve.")
    except Exception:
        pass
    try:
        import activelabel
        st = maintainer.loop_stats()
        if st["proposed"] or st["applied"]:
            lines.append(f"Maintainer, last 30 days: {st['proposed']} proposed, {st['applied']} applied, {st['rolled_back']} rolled back.")
        al = activelabel.stats(con)
        if al["active"]["n"] >= 5 and al["random"]["rate"] is not None:
            lines.append(f"Chosen questions: you and the scorer were 2+ stars apart on {round(100 * al['active']['rate'])}% of {al['active']['n']} chosen stories vs {round(100 * al['random']['rate'])}% of random ones.")
    except Exception:
        pass
    c = cost(con, now)
    lines.append(f"AI spend: ${c['week']:.2f} this week, ${c['total']:.2f} this month" + (f" of ${c['budget']}" if c["budget"] else "") + f" (on pace for ${c['projected']:.2f}).")
    try:
        import phonecheck
        pl = phonecheck.report_line(con)
        if pl:
            lines.append(pl)
    except Exception:
        pass
    try:
        import notifier
        st = [s for s in notifier.stats(con, now) if s["week"]]
        if st:
            lines.append(f"Pushes this week: {sum(s['week'] for s in st)} (" + ", ".join(f"{s['label'].split(' (')[0].lower()} {s['week']}" for s in st[:4]) + ").")
        sg = notifier.suggest(con, now)
        if sg:
            lines.append("Noisy: " + ", ".join(s["label"].split(" (")[0].lower() for s in sg[:3]) + " could go to the daily digest (Admin > Notifications).")
    except Exception:
        pass
    try:
        tr = trust(con)
        parts = []
        for name, label in (("verify", "Verify"), ("coverage", "Compare coverage")):
            if tr[name]["n"]:
                parts.append(f"{label} {tr[name]['up']} right / {tr[name]['down']} wrong")
        if tr["autocheck"]["n"]:
            parts.append(f"auto forecast checks {tr['autocheck']['confirmed']} confirmed / {tr['autocheck']['overridden']} overridden")
        if parts:
            lines.append("Your reactions to the checkers: " + ", ".join(parts) + ".")
    except Exception:
        pass
    lk = db.lock_events(7, now)
    if lk["total"]:
        lines.append(f"Database lock waits: {lk['total']} this week (" + ", ".join(f"{k} {v}" for k, v in sorted(lk["by_source"].items(), key=lambda kv: -kv[1])[:3]) + ").")
    return lines


def trust(con):
    """How much to trust the checkers, from your own reactions: {verify:{up,down}, coverage:{up,down}, autocheck:{confirmed,overridden}}."""
    import check
    import predictions
    return {**check.feedback_stats(con), "autocheck": predictions.autocheck_stats(con)}


def last_report(con):
    r = con.execute("SELECT v FROM meta WHERE k='selfreport'").fetchone()
    return json.loads(r[0]) if r else None


def ensure_weekly(con, cfg=None, now=None):
    """enrich.py hook: Sunday after 17:30 local, once per ISO week."""
    t = time.localtime(now or time.time())
    week = time.strftime("%G-W%V", t)
    if t.tm_wday != 6 or (t.tm_hour, t.tm_min) < (17, 30):
        return 0
    if (con.execute("SELECT v FROM meta WHERE k='selfreport_week'").fetchone() or [""])[0] == week:
        return 0
    lines = report(con, now)
    if cfg is None:
        import tomllib
        cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    import notifier
    notifier.send(cfg, "report", "How your app did this week", "\n".join(lines), con, click=cfg.get("public_url") and cfg["public_url"] + "#self", tags=["bar_chart"])
    con.execute("INSERT OR REPLACE INTO meta VALUES('selfreport', ?)", (json.dumps({"ts": int(now or time.time()), "week": week, "lines": lines}),))
    con.execute("INSERT OR REPLACE INTO meta VALUES('selfreport_week', ?)", (week,))
    con.commit()
    return 1
