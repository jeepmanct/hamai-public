#!/usr/bin/env python3
"""Cost versus quality, per feature: is there a cheaper way to do a job that is just as good?

  costcheck.py [--feature scorer] [--dry]     weekly (Sundays); --dry lists what would run and stops before any model call

Each feature has a few variants. Every variant is run on the SAME inputs, its real token cost is measured, and its quality is measured against something
that is not the model's own opinion:
  scorer   the stories you rated (answer key) + the reading levels you gave: importance average miss, share within one star, level agreement.
           variants: standard | lean (no 'why' line, fewer output tokens) | no-article (never fetch article text). 'standard' runs twice so the
           difference between two identical runs (the noise) is known; a variant must stay within that noise (at least 0.05 stars) to count as equal.

A variant is RECOMMENDED when it is clearly cheaper (>= 15%) and not worse than the baseline beyond the tolerance. Nothing changes by itself on the
first sighting: you press "Use this" in the Self tab (or --adopt feature=variant). A variant that is in use is re-measured every week and goes back to
the baseline automatically if it falls outside the tolerance. Choices live in meta 'cost_choice'; history in costcheck-history.jsonl.
The scorer check measures the scorer's judgments (importance, level, relevance). It cannot judge prose, so no variant touches the summary text.
"""
import json
import sys
import time

import db
import llm

BASELINE = {"scorer": "standard"}
SAVE_MIN = 0.15            # must be at least this much cheaper
TOL_MISS, TOL_W1 = 0.05, 0.03
HISTORY = db.ROOT / "costcheck-history.jsonl"


# ---------- what is in use ----------

def _meta(con, k, default=None):
    r = con.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r[0] if r else default


def choices(con=None):
    own = con is None
    con = con or db.connect()
    try:
        return json.loads(_meta(con, "cost_choice", "{}") or "{}")
    except ValueError:
        return {}
    finally:
        if own:
            con.close()


def chosen(feature, default=None):
    """The variant a job should use now (the baseline unless you adopted another)."""
    v = choices().get(feature)
    return v if v else (default or BASELINE.get(feature))


def _log(entry):
    with open(HISTORY, "a") as f:
        f.write(json.dumps({"ts": int(time.time()), **entry}) + "\n")


def adopt(con, feature, variant, why="owner"):
    if feature not in BASELINE:
        raise ValueError("unknown feature")
    res = json.loads(_meta(con, "costcheck", "{}") or "{}").get(feature, {})
    if variant != BASELINE[feature] and variant not in res.get("variants", {}):
        raise ValueError("that variant has not been measured yet")
    ch = choices(con)
    ch[feature] = variant
    con.execute("INSERT OR REPLACE INTO meta VALUES('cost_choice', ?)", (json.dumps(ch),))
    con.commit()
    _log({"feature": feature, "adopted": variant, "why": why})
    if variant != BASELINE[feature] and not why.startswith(("auto-revert", "ledger")):
        try:
            import ledger
            ledger.record(con, "cost", f"{feature}:{variant}", f"{feature} switched to the '{variant}' variant (cheaper, measured as no worse)",
                          primary="cost_per_story" if feature == "scorer" else None, guards=("scorer_miss", "selftest_failed") if feature == "scorer" else ("selftest_failed",))
        except Exception:
            pass


# ---------- the verdict (pure, tested without any model) ----------

def verdict(variants, baseline, kind):
    """variants: {name: {'cost': per-unit USD, 'miss': .., 'w1': .., 'noise': optional}}. -> {'tolerance': .., 'ok': {name: (bool, reason)}, 'recommend': name or None}"""
    base = variants[baseline]
    noise = base.get("noise") or 0
    tol_miss, tol_w1 = max(TOL_MISS, noise), TOL_W1
    ok, best = {}, None
    for name, v in variants.items():
        if name == baseline:
            continue
        saving = 1 - v["cost"] / base["cost"] if base["cost"] else 0
        worse = (v["miss"] - base["miss"] > tol_miss) or (base["w1"] - v["w1"] > tol_w1)
        if worse:
            ok[name] = (False, f"quality drops beyond the noise (miss {v['miss']:.2f} vs {base['miss']:.2f})")
        elif saving < SAVE_MIN:
            ok[name] = (False, f"only {round(100 * saving)}% cheaper")
        else:
            ok[name] = (True, f"{round(100 * saving)}% cheaper, quality within the noise")
            if best is None or v["cost"] < variants[best]["cost"]:
                best = name
    return {"tolerance": round(tol_miss, 2), "ok": {k: list(v) for k, v in ok.items()}, "recommend": best}


# ---------- scorer ----------

def _labels(con):
    import gold
    gold.ensure(con)
    rows = con.execute("SELECT i.*, g.score AS mine FROM gold g JOIN items i ON i.id=g.item_id WHERE g.score>=1 AND COALESCE(g.src,'')!='viewers' AND i.enriched=2").fetchall()
    lvl = {}
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='level_gold'").fetchone():
        lvl = {r["item_id"]: r["level"] for r in con.execute("SELECT item_id, level FROM level_gold")}
    return [dict(r) for r in rows], lvl


def _score(rows, system, leads):
    """Run the scorer over rows in batches of 15 like enrich.py. -> ({id: (importance, level)}, cost USD, failed batches)"""
    import enrich
    out, usd, failed = {}, 0.0, 0
    for i in range(0, len(rows), 15):
        batch = rows[i:i + 15]
        arr = None
        for _ in range(2):
            try:
                arr, u = llm.ask_json(system, enrich.build_prompt(batch, leads), purpose="costcheck", effort="low")
                usd += llm.cost(llm.MODEL, u.get("input_tokens", 0), u.get("output_tokens", 0), u.get("cache_read_input_tokens", 0) or 0, u.get("cache_creation_input_tokens", 0) or 0)
                break
            except Exception as ex:
                print(f"  costcheck batch retry: {type(ex).__name__}", file=sys.stderr)
        if arr is None:
            failed += 1
            continue
        for o in arr:
            n = int(o.get("i", -1))
            if 0 <= n < len(batch) and o.get("relevant", True) and o.get("importance"):
                out[batch[n]["id"]] = (int(o["importance"]), o.get("level"))
    return out, usd, failed


def _quality(scored, rows, lvl):
    mine = {r["id"]: r["mine"] for r in rows}
    pairs = [(mine[i], s[0]) for i, s in scored.items() if i in mine]
    lp = [(lvl[i], s[1]) for i, s in scored.items() if i in lvl and isinstance(s[1], int)]
    if not pairs:
        return None
    return {"n": len(pairs), "miss": sum(abs(a - b) for a, b in pairs) / len(pairs), "w1": sum(abs(a - b) <= 1 for a, b in pairs) / len(pairs),
            "level_w1": (sum(abs(a - b) <= 1 for a, b in lp) / len(lp)) if len(lp) >= 10 else None}


def run_scorer(con, rows=None, lvl=None, score=None):
    import enrich
    if rows is None:
        rows, lvl = _labels(con)
    rows = sorted(rows, key=lambda r: r["id"])
    if len(rows) < 40:
        return {"status": f"needs 40 rated stories (have {len(rows)})"}
    leads_all = enrich.prefetch_leads([dict(r) for r in rows]) if score is None else {}
    plan = [("standard", "standard"), ("standard (again)", "standard"), ("lean", "lean"), ("no-article", "no-article")]
    res, base_runs = {}, []
    for label, v in plan:
        system = enrich.system_for(v)
        leads = {} if v == "no-article" else leads_all
        scored, usd, failed = (score or _score)(rows, system, leads)
        q = _quality(scored, rows, lvl or {})
        if not q or failed > 1:
            return {"status": f"{label}: too many failed batches, try again later"}
        q["cost"] = usd / len(rows)
        res[label] = q
        if v == "standard":
            base_runs.append(q)
    a, b = base_runs
    std = {"cost": (a["cost"] + b["cost"]) / 2, "miss": (a["miss"] + b["miss"]) / 2, "w1": (a["w1"] + b["w1"]) / 2, "noise": abs(a["miss"] - b["miss"]), "n": a["n"]}
    variants = {"standard": std, "lean": res["lean"], "no-article": res["no-article"]}
    out = {"status": "ok", "unit": "per story", "variants": {k: {x: (round(y, 5) if isinstance(y, float) else y) for x, y in v.items()} for k, v in variants.items()}}
    out.update(verdict(variants, "standard", "scorer"))
    return out


# ---------- driver ----------

def review_in_use(con, feature, result):
    """A variant already in use that no longer passes goes back to the baseline."""
    cur = choices(con).get(feature)
    if not cur or cur == BASELINE[feature] or result.get("status") != "ok":
        return ""
    ok = result.get("ok", {}).get(cur)
    if ok is not None and not ok[0] and "cheaper" not in ok[1]:
        adopt(con, feature, BASELINE[feature], why=f"auto-revert: {ok[1]}")
        return f"{feature}: '{cur}' went back to '{BASELINE[feature]}' ({ok[1]})"
    return ""


def run(con, features=None, dry=False):
    notes = []
    for feature in features or list(BASELINE):
        if dry:
            notes.append(f"{feature}: would measure (costs a few cents)")
            continue
        res = run_scorer(con)
        res["ts"] = int(time.time())
        all_ = json.loads(_meta(con, "costcheck", "{}") or "{}")
        all_[feature] = res
        con.execute("INSERT OR REPLACE INTO meta VALUES('costcheck', ?)", (json.dumps(all_),))
        con.commit()
        _log({"feature": feature, "result": {k: res.get(k) for k in ("status", "recommend", "tolerance")}})
        back = review_in_use(con, feature, res)
        if back:
            notes.append(back)
        if res.get("status") != "ok":
            notes.append(f"{feature}: {res.get('status')}")
        elif res.get("recommend"):
            notes.append(f"{feature}: '{res['recommend']}' looks as good and cheaper, see the Self tab")
        else:
            notes.append(f"{feature}: no cheaper variant is as good")
    return notes


def state(con):
    """For the Self tab: the latest measurements plus what is in use."""
    all_ = json.loads(_meta(con, "costcheck", "{}") or "{}")
    ch = choices(con)
    return {"results": all_, "in_use": {f: ch.get(f) or BASELINE[f] for f in BASELINE}, "baseline": BASELINE}


def main():
    import maintainer
    con = db.connect()
    if "--adopt" in sys.argv:
        f, v = sys.argv[sys.argv.index("--adopt") + 1].split("=")
        adopt(con, f, v)
        print(f"{f} now uses {v}")
        return
    dry = "--dry" in sys.argv
    if not dry and maintainer.over_budget():
        print("costcheck skipped: AI budget is 90% used")
        return
    feats = [sys.argv[sys.argv.index("--feature") + 1]] if "--feature" in sys.argv else None
    for n in run(con, feats, dry):
        print(n)


if __name__ == "__main__":
    main()
