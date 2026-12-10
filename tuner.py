#!/usr/bin/env python3
"""Numeric settings that tune themselves from the app's own results, one small step a week, inside fixed bounds.

  tuner.py [--dry]     weekly from tune_sources.py (Mondays)

  dedupe_threshold  how alike two stories' meanings must be before Haiku is asked whether they are the same event (dedupe.py).
                    Haiku makes the final call on every candidate, so this setting only trades missed duplicates against wasted questions. Every judged pair is
                    recorded (tune_cases: cosine, did Haiku group it). If 30%+ of the pairs in the lowest 0.02 band were duplicates, more are probably just under
                    the line: lower it 0.01. If under 8% were, that band wastes questions: raise it 0.01. Needs 15 pairs in the band.
  alert_daily_max   pushes per day. If under 25% of the stories pushed in the last 14 days were opened, saved or voted by you, push one fewer per day; if 60%+ were
                    AND the cap was reached on 3+ days, one more. Needs 15 pushes.
A change is limited to one step per setting per week, stays in its bounds, is written to the change ledger (ledger.py) and is undone automatically if the metric it
was meant to move gets worse over the next 14 days. Current values are in meta 'tuned'; settings you leave alone keep their defaults.
"""
import json
import sys
import time

import db

PARAMS = {"dedupe_threshold": {"default": 0.86, "lo": 0.80, "hi": 0.90, "step": 0.01, "metric": "grouped_share", "kind": float},
          "alert_daily_max": {"default": 8, "lo": 3, "hi": 12, "step": 1, "metric": "push_engage", "kind": int}}
BAND, BAND_MIN_N, LOWER_AT, RAISE_AT = 0.02, 15, 0.30, 0.08
ENGAGE_LOW, ENGAGE_HIGH, ENGAGE_MIN_PUSHES = 0.25, 0.60, 15
WEEK = 7 * 86400 - 3600


def ensure(con):
    con.execute("CREATE TABLE IF NOT EXISTS tune_cases (kind TEXT NOT NULL, ts INTEGER NOT NULL, x REAL NOT NULL, y INTEGER NOT NULL)")
    con.execute("CREATE INDEX IF NOT EXISTS tune_cases_kind ON tune_cases(kind, ts)")


def _tuned(con):
    try:
        r = con.execute("SELECT v FROM meta WHERE k='tuned'").fetchone()
        return json.loads(r[0]) if r else {}
    except Exception:
        return {}


def value(name, default=None, con=None):
    """The setting in force: the tuned value (clamped to its bounds) or the default. Never raises."""
    p = PARAMS.get(name, {})
    dflt = default if default is not None else p.get("default")
    try:
        v = _tuned(con or db.connect()).get(name)
        if v is None:
            return dflt
        return p["kind"](min(p["hi"], max(p["lo"], v))) if p else v
    except Exception:
        return dflt


def _set(con, name, v):
    t = _tuned(con)
    t[name] = v
    con.execute("INSERT OR REPLACE INTO meta VALUES('tuned', ?)", (json.dumps(t),))
    con.commit()


def revert(con, name, old):
    p = PARAMS[name]
    old = p["kind"](old) if old is not None else p["default"]
    _set(con, name, old)
    return f"{name} went back to {old}"


def record_pairs(con, cases, now=None):
    """cases: [(cosine, grouped 0/1)] from one Haiku-judged batch."""
    if not cases:
        return
    ensure(con)
    now = int(now or time.time())
    con.executemany("INSERT INTO tune_cases(kind,ts,x,y) VALUES('dedupe',?,?,?)", [(now, float(x), int(y)) for x, y in cases])
    con.execute("DELETE FROM tune_cases WHERE ts<?", (now - 60 * 86400,))


# ---------- the rules (pure functions, tested without a database) ----------

def dedupe_rule(cases, t):
    """cases: [(cosine, grouped)]. -> (new threshold, reason) or (None, reason)."""
    p = PARAMS["dedupe_threshold"]
    band = [y for x, y in cases if t <= x < t + BAND]
    if len(band) < BAND_MIN_N:
        return None, f"collecting: {len(band)} judged pairs in the lowest band (need {BAND_MIN_N})"
    rate = sum(band) / len(band)
    if rate >= LOWER_AT and t - p["step"] >= p["lo"] - 1e-9:
        return round(t - p["step"], 3), f"{round(100 * rate)}% of {len(band)} pairs just above the line were duplicates: more are probably just below it"
    if rate < RAISE_AT and t + p["step"] <= p["hi"] + 1e-9:
        return round(t + p["step"], 3), f"only {round(100 * rate)}% of {len(band)} pairs in the lowest band were duplicates: questions wasted"
    return None, f"{round(100 * rate)}% of {len(band)} pairs in the lowest band were duplicates: about right"


def alert_rule(engage, pushes, cap, days_at_cap):
    p = PARAMS["alert_daily_max"]
    if engage is None or pushes < ENGAGE_MIN_PUSHES:
        return None, f"collecting: {pushes} pushes in 14 days (need {ENGAGE_MIN_PUSHES})"
    if engage < ENGAGE_LOW and cap - 1 >= p["lo"]:
        return cap - 1, f"you acted on only {round(100 * engage)}% of {pushes} pushes: fewer per day"
    if engage >= ENGAGE_HIGH and days_at_cap >= 3 and cap + 1 <= p["hi"]:
        return cap + 1, f"you acted on {round(100 * engage)}% of {pushes} pushes and the cap was reached on {days_at_cap} days: one more per day"
    return None, f"{round(100 * engage)}% of {pushes} pushes were acted on: about right"


# ---------- weekly step ----------

def _due(con, name, now):
    r = con.execute("SELECT v FROM meta WHERE k=?", ("tuner_last:" + name,)).fetchone()
    return not r or now - float(r[0]) >= WEEK


def run(con, dry=False, now=None):
    """-> list of notes (one per setting that moved or is still collecting)."""
    import ledger
    ensure(con)
    now = int(now or time.time())
    notes = []
    # dedupe threshold
    cur = value("dedupe_threshold", con=con)
    cases = [(r[0], r[1]) for r in con.execute("SELECT x, y FROM tune_cases WHERE kind='dedupe' AND ts>=?", (now - 28 * 86400,))]
    new, why = dedupe_rule(cases, cur)
    notes.append(f"dedupe_threshold {cur}: {why}")
    if new is not None and _due(con, "dedupe_threshold", now) and not dry:
        _set(con, "dedupe_threshold", new)
        con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("tuner_last:dedupe_threshold", str(now)))
        ledger.record(con, "threshold", f"dedupe_threshold:{cur}", f"dedupe threshold {cur} -> {new}: {why}", primary="grouped_share", now=now)
        notes[-1] = f"dedupe_threshold {cur} -> {new} ({why})"
    # alert cap
    cap = int(value("alert_daily_max", con=con))
    pushes = len(ledger.pushed_ids(con, now))
    eng = ledger.push_engagement(con, now)
    at_cap = len([1 for r in con.execute("SELECT date(ts,'unixepoch','localtime') d, count(*) n FROM notif_log WHERE kind='story' AND ts>=? GROUP BY d", (now - 14 * 86400,)) if r["n"] >= cap])
    new, why = alert_rule(eng, pushes, cap, at_cap)
    notes.append(f"alert_daily_max {cap}: {why}")
    if new is not None and _due(con, "alert_daily_max", now) and not dry:
        _set(con, "alert_daily_max", new)
        con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("tuner_last:alert_daily_max", str(now)))
        ledger.record(con, "threshold", f"alert_daily_max:{cap}", f"alerts per day {cap} -> {new}: {why}", primary="push_engage", now=now)
        notes[-1] = f"alert_daily_max {cap} -> {new} ({why})"
    con.commit()
    return notes


def state(con):
    t = _tuned(con)
    return {n: {"value": value(n, con=con), "default": p["default"], "tuned": n in t, "lo": p["lo"], "hi": p["hi"]} for n, p in PARAMS.items()}


def main():
    con = db.connect()
    for n in run(con, dry="--dry" in sys.argv):
        print(n)


if __name__ == "__main__":
    main()
