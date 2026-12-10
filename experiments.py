#!/usr/bin/env python3
"""Learning-style experiments: tiny A/B tests of how courses and sessions are built, judged by whether you finish them.

  course_length    'short' (4-5 stories) vs 'long' (7-8)
  term_placement   'upfront' (all terms first) vs 'spread' (a term between every two stories)
  session_size     'three' vs 'five' items in today's session

assign() gives each new course / session an arm: balanced until every arm has MIN_PER_ARM settled results, then mostly the arm that is doing better
(EXPLORE of the time it still tries the other, so a bad early streak can correct itself). settle() records the outcome once the thing is old enough:
the share of course steps you finished 14 days after it was made (or at once, if finished), or the share of a session's items you ticked off by the end of that day.
A result is only called a lead when each arm has MIN_PER_ARM settled outcomes and the gap is at least LEAD_GAP. Switch everything off with meta experiments_off=1.
"""
import json
import random
import time

import db

EXPERIMENTS = {
    "course_length": {"short": "4-5 stories", "long": "7-8 stories"},
    "term_placement": {"upfront": "all terms first", "spread": "a term between every two stories"},
    "session_size": {"three": "3 items", "five": "5 items"},
}
DEFAULT_ARM = {"course_length": "long", "term_placement": "upfront", "session_size": "five"}
MIN_PER_ARM, EXPLORE, LEAD_GAP, COURSE_SETTLE_DAYS = 4, 0.2, 0.10, 14
SCHEMA = "CREATE TABLE IF NOT EXISTS exp_assign (exp TEXT NOT NULL, subject TEXT NOT NULL, arm TEXT NOT NULL, ts INTEGER NOT NULL, outcome REAL, PRIMARY KEY (exp, subject));"


def ensure(con):
    con.executescript(SCHEMA)


def enabled(con):
    r = con.execute("SELECT v FROM meta WHERE k='experiments_off'").fetchone() if con.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone() else None
    return not (r and r[0] == "1")


def _arm_stats(con, exp):
    out = {a: {"assigned": 0, "settled": 0, "sum": 0.0} for a in EXPERIMENTS[exp]}
    for r in con.execute("SELECT arm, count(*) n, count(outcome) s, COALESCE(sum(outcome),0) t FROM exp_assign WHERE exp=? GROUP BY arm", (exp,)):
        if r["arm"] in out:
            out[r["arm"]] = {"assigned": r["n"], "settled": r["s"], "sum": r["t"]}
    return out


def assign(con, exp, subject, rng=None, now=None):
    """The arm for this subject (sticky: asking again returns the same arm). The default arm when experiments are off."""
    ensure(con)
    if exp not in EXPERIMENTS:
        raise ValueError("unknown experiment")
    have = con.execute("SELECT arm FROM exp_assign WHERE exp=? AND subject=?", (exp, subject)).fetchone()
    if have:
        return have["arm"]
    if not enabled(con):
        return DEFAULT_ARM[exp]
    rng = rng or random
    st = _arm_stats(con, exp)
    arms = list(EXPERIMENTS[exp])
    if all(st[a]["settled"] >= MIN_PER_ARM for a in arms):
        best = max(arms, key=lambda a: (st[a]["sum"] + 0.5) / (st[a]["settled"] + 1))   # smoothed mean outcome
        arm = best if rng.random() >= EXPLORE else rng.choice([a for a in arms if a != best])
    else:
        low = min(st[a]["assigned"] for a in arms)
        arm = rng.choice([a for a in arms if st[a]["assigned"] == low])
    con.execute("INSERT INTO exp_assign(exp,subject,arm,ts) VALUES(?,?,?,?)", (exp, subject, arm, int(now or time.time())))
    con.commit()
    return arm


def settle(con, now=None):
    """Record outcomes for courses and sessions that are old enough. Returns how many were settled."""
    ensure(con)
    now = now or int(time.time())
    done = 0
    for r in con.execute("SELECT exp, subject, ts FROM exp_assign WHERE outcome IS NULL").fetchall():
        kind, _, ref = r["subject"].partition(":")
        out = None
        if kind == "course":
            c = con.execute("SELECT steps, ts FROM courses WHERE id=?", (int(ref),)).fetchone() if ref.isdigit() else None
            if c is None:
                out = -1                                              # the course was deleted: not an outcome, dropped below
            else:
                steps = json.loads(c["steps"])
                share = sum(1 for s in steps if s.get("done")) / max(1, len(steps))
                if share >= 1 or now - c["ts"] >= COURSE_SETTLE_DAYS * 86400:
                    out = share
        elif kind == "session":
            if ref < time.strftime("%Y-%m-%d", time.localtime(now)):    # the day is over
                n_done = con.execute("SELECT count(*) FROM coach_session WHERE day=?", (ref,)).fetchone()[0] if con.execute("SELECT 1 FROM sqlite_master WHERE name='coach_session'").fetchone() else 0
                size = DEFAULT_SIZES.get(r["exp"], {}).get(con.execute("SELECT arm FROM exp_assign WHERE exp=? AND subject=?", (r["exp"], r["subject"])).fetchone()["arm"], 5)
                out = min(1.0, n_done / size)
        if out == -1:
            con.execute("DELETE FROM exp_assign WHERE exp=? AND subject=?", (r["exp"], r["subject"]))
        elif out is not None:
            con.execute("UPDATE exp_assign SET outcome=? WHERE exp=? AND subject=?", (out, r["exp"], r["subject"]))
            done += 1
    con.commit()
    return done


DEFAULT_SIZES = {"session_size": {"three": 3, "five": 5}}


def results(con):
    ensure(con)
    out = []
    for exp, arms in EXPERIMENTS.items():
        st = _arm_stats(con, exp)
        rows = [{"arm": a, "label": arms[a], "assigned": st[a]["assigned"], "settled": st[a]["settled"],
                 "mean": round(st[a]["sum"] / st[a]["settled"], 2) if st[a]["settled"] else None, "default": a == DEFAULT_ARM[exp]} for a in arms]
        lead = None
        if all(r["settled"] >= MIN_PER_ARM for r in rows):
            top = max(rows, key=lambda r: r["mean"])
            if top["mean"] - min(r["mean"] for r in rows) >= LEAD_GAP:
                lead = top["arm"]
        out.append({"exp": exp, "arms": rows, "lead": lead})
    return out
