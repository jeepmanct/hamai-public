#!/usr/bin/env python3
"""Summarize, categorize and score new items with Claude (falls back to keyword tags with no API key).

  enrich.py [--limit N]     cron: every 30 min after collector.py
"""
import argparse
import json
import re
import sys
import time
import tomllib


import db
import learn
import llm
import rank

CATEGORIES = ["gear-release", "digital-modes", "software", "technical", "dx-contests", "regulatory",
              "clubs-events", "emcomm", "homebrew", "how-to-opinion", "other"]
# Importance is defined around the reader (an active licensed amateur radio operator) and checked against your hand ratings
# (tasteeval.py, rubric.py). Changing it moves every score, so
# alert and source-tuner thresholds are tied to it (see config.toml alert_*, tune_sources.py, meta rubric_since).
DEFAULT_IMPORTANCE_LINE = (' "importance": 1-5, how much this matters to an active licensed amateur radio operator who works HF/VHF/UHF, digital modes, DX and contests. '
                   "5 = hobby-shifting (major licensing or band-plan rule change, loss or gain of spectrum, big new radio from a major maker, rare top-10 DXpedition on the air, major emergency activation); "
                   "4 = important with concrete impact (notable new rig, antenna or software release, regulatory proposal open for comment, big contest or DXpedition announcement, solar/propagation event); "
                   "3 = useful and notable (practical how-to or review, club or hamfest news worth knowing, firmware update, satellite news); "
                   "2 = incremental or narrow (minor update, local club notice, routine announcement); "
                   "1 = noise (promotion, classified ad, little or no substance),")
DEFAULT_LEVEL_DEF = ("1 = a new licensee or curious newcomer can follow it: news, events, plain explainers, operating stories; "
                     "2 = needs some radio background: technical reviews, antenna and station-building posts, digital-mode setup; 3 = expert-level: RF engineering, circuit design, propagation science, maths")


def valid_level_def(t):
    """The level definition becomes prompt text: one plain line that defines all three levels, no links or code."""
    return (isinstance(t, str) and "\n" not in t and 120 <= len(t) <= 700 and all(f"{n} = " in t for n in "123") and "http" not in t.lower()
            and "`" not in t and "reply" not in t.lower() and "json" not in t.lower())


def _level_def():
    import selfimprove
    t = selfimprove.active("level", DEFAULT_LEVEL_DEF)
    return t if valid_level_def(t) else DEFAULT_LEVEL_DEF   # adopted by selfimprove.py only after beating the default on levels you rated


ACTIVE_RUBRIC = db.ROOT / "rubric-active.txt"   # written by rubric.py only after a candidate beat this one on stories you rated (it keeps the history)


def valid_rubric_line(t):
    """A rubric line is prompt text, so only accept the exact shape of the default: one line, importance 1-5, all five levels, no links."""
    return (isinstance(t, str) and "\n" not in t and 300 <= len(t) <= 1100 and t.startswith(' "importance": 1-5') and t.endswith(",")
            and all(f"{n} = " in t for n in "12345") and "http" not in t.lower() and "`" not in t)


def _active_rubric():
    try:
        t = ACTIVE_RUBRIC.read_text().rstrip("\n")
        if valid_rubric_line(t):
            return t
    except OSError:
        pass
    return DEFAULT_IMPORTANCE_LINE


IMPORTANCE_LINE = _active_rubric()
LEVEL_DEF = _level_def()
SYSTEM = f"""You curate an amateur (ham) radio news reference for a licensed operator who wants to keep up with the hobby and keep learning.
For each numbered item (title, source, snippet) return an object:
 "i": the item number,
 "relevant": false if it is not substantively about amateur radio (ham radio operating, licensing, gear, antennas, propagation, DX, contests, digital modes, satellites, emergency communications, clubs). Generic electronics, CB, scanners or broadcast news count only when they clearly concern hams,
 "summary": 1-2 plain sentences saying what it is and why it matters; use only facts in the input, never invent specifics,
 "category": one of {CATEGORIES},
 "tags": up to 4 short lowercase tags, using band, mode, maker or organisation names where relevant (e.g. "20m", "ft8", "icom", "arrl", "pota"),
{IMPORTANCE_LINE}
 "level": 1-3, how hard it is to follow for someone new to ham radio ({LEVEL_DEF}).
 "status": how solid the story is: "official" = the SOURCE ITSELF is the maker, club, national society, regulator or DXpedition announcing its own news (release notes, their own bulletin or blog); judge by who published it, not by the topic, so a news site reporting a maker's announcement is "reported"; "reported" = independent reporting of facts with named sources or documents; "rumor" = unconfirmed (leaks, "sources say", speculation, predictions); "opinion" = commentary, analysis, tutorials, interviews,
 "reason": at most 12 words on why it got that importance (e.g. "new HF transceiver from a major maker"); judge only from the input.
Reply with ONLY a JSON array of these objects."""

REASON_LINE = [l for l in SYSTEM.splitlines() if l.startswith(' "reason":')][0]
VARIANTS = {"standard": "today's prompt and article text for thin stories",
            "lean": "no one-line 'why it scored' (fewer output tokens; the card loses its why-label)",
            "no-article": "never fetch article text for thin stories (fewer input tokens, thinner stories judged on the headline)"}


def system_for(variant="standard"):
    """The scorer's system prompt for a cost variant (costcheck.py measures each against your ratings before any is used)."""
    return SYSTEM.replace(REASON_LINE + "\n", "") if variant == "lean" else SYSTEM


KEYWORDS = {"ft8": "ft8", "ft4": "ft8", "wsjt": "wsjt-x", "dmr": "dmr", "d-star": "d-star", "fusion": "ysf", "winlink": "winlink",
            "pota": "pota", "sota": "sota", "dxpedition": "dxpedition", "contest": "contest", "arrl": "arrl", "rsgb": "rsgb", "fcc": "fcc",
            "antenna": "antennas", "propagation": "propagation", "solar": "propagation", "satellite": "satellites", "iss": "satellites",
            "icom": "icom", "yaesu": "yaesu", "kenwood": "kenwood", "elecraft": "elecraft", "flexradio": "flexradio", "sdr": "sdr",
            "ares": "emcomm", "emergency": "emcomm", "cw": "cw", "morse": "cw", "qrp": "qrp", "hamfest": "hamfest"}


THIN = 200                      # feed text shorter than this is "thin": the scorer would be judging a headline
LEAD_CHARS = 700                # how much of the article's opening to give the scorer
LEAD_BUDGET_S = 90              # stop waiting for slow pages after this long; those stories just use the feed text
NO_LEAD_HOSTS = ("news.google.com", "reddit.com", "youtube.com", "youtu.be", "x.com", "twitter.com", "bsky.app", "github.com")


def lead_text(row):
    """Opening of the article for stories whose feed text is thin ('' when not applicable or the page gives nothing readable).
    Fetched through discover.safe_get (public hosts only) and never stored: only the first few hundred characters are used."""
    import urllib.parse as up
    if len(row["snippet"] or "") >= THIN or row["kind"] in ("video", "podcast", "added"):
        return ""
    host = (up.urlparse(row["url"]).hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in NO_LEAD_HOSTS):
        return ""
    try:
        import discover
        import notes
        page, _ = discover.safe_get(row["url"], limit=600_000)
        got = notes.extract(page)
        if got["words"] < 60:
            return ""
        text = " ".join(t for k, t in got["blocks"] if k in ("p", "h", "li"))
        return re.sub(r"\s+", " ", text).strip()[:LEAD_CHARS]
    except Exception:
        return ""


def prefetch_leads(rows):
    """{row id: article opening} for the thin-snippet rows, fetched in parallel with an overall time cap."""
    from concurrent.futures import ThreadPoolExecutor, wait
    todo = [r for r in rows if len(r["snippet"] or "") < THIN and r["kind"] not in ("video", "podcast", "added")]
    if not todo:
        return {}
    pool = ThreadPoolExecutor(8)
    futs = {pool.submit(lead_text, r): r["id"] for r in todo}
    done, _ = wait(futs, timeout=LEAD_BUDGET_S)
    pool.shutdown(wait=False, cancel_futures=True)
    return {futs[f]: f.result() for f in done if f.result()}


def build_prompt(batch, leads=None):
    leads = leads or {}
    parts = []
    for n, r in enumerate(batch):
        lead = leads.get(r["id"], "")
        parts.append(f"[{n}] {r['title']}\nSource: {r['source']}\nSnippet: {r['snippet'][:400]}" + (f"\nArticle start: {lead}" if lead else ""))
    return "\n\n".join(parts)


STATUSES = ("official", "reported", "rumor", "opinion")


def clean_status(o, kind):
    """The scorer's status, made safe: unknown values become '' and an organization's own feed (kind lab) or a technical/research feed is a primary source unless called opinion."""
    st = str(o.get("status") or "").strip().lower()
    st = st if st in STATUSES else ""
    if kind in ("lab", "research") and st in ("", "reported", "rumor"):
        return "official"
    if kind in ("news", "community") and st == "official":
        return "reported"   # a news outlet or a forum is never the primary source, whatever the story is about
    return st


def clean_reason(o):
    return re.sub(r"\s+", " ", str(o.get("reason") or "")).strip().strip(".")[:90]


def fallback(row):
    text = (row["title"] + " " + row["snippet"]).lower()
    tags = sorted({v for k, v in KEYWORDS.items() if re.search(r"\b" + re.escape(k) + r"\b", text)})[:4]   # whole words: "iss" is not "mission"
    return {"relevant": True, "summary": row["snippet"][:240], "category": "other", "tags": tags, "importance": 0}


def watched_sources(cfg):
    """Names of the feeds added in the batch the config says to watch (alert_new_sources_since = the batch's `since` date in sources.json)."""
    since = cfg.get("alert_new_sources_since")
    if not since or not cfg.get("alert_new_sources_min"):
        return set()
    try:
        feeds = json.load(open(db.ROOT / "sources.json")).get("feeds", [])
    except Exception:
        return set()
    return {f["name"] for f in feeds if f.get("since") == since}


def alert_wanted(r, cfg, follows, watch=frozenset()):
    """Push rule: 5 stars (alert_min_importance), 4 for a followed topic, or alert_new_sources_min for the watched new sources."""
    text = (r["title"] + " " + r["tags"]).lower()
    if r["importance"] >= cfg.get("alert_min_importance", 5) or any(t in text for t in follows):   # followed topics alert from 4 stars
        return True
    return r["source"] in watch and r["importance"] >= cfg.get("alert_new_sources_min", 99)


def cfg_cap(cfg):
    """Pushes per day: config.toml's alert_daily_max, moved a step at a time by tuner.py from what you actually act on."""
    try:
        import tuner
        return int(tuner.value("alert_daily_max", cfg.get("alert_daily_max", 8)))
    except Exception:
        return cfg.get("alert_daily_max", 8)


def pick_alerts(cands, sent_today, recent_sent, cfg, follows, watch, per_run=3):
    """Choose which candidate stories to push: one push per story (dedupe group or near-identical title), within a daily budget.
    cands = rows ordered best first; sent_today = pushes already sent since local midnight; recent_sent = [(group key, title)] pushed in the last 2 days."""
    budget = min(per_run, cfg_cap(cfg) - sent_today)
    seen_keys = {k for k, _ in recent_sent}
    seen_titles = [t for _, t in recent_sent]
    out = []
    for r in cands:
        if len(out) >= budget:
            break
        if not alert_wanted(r, cfg, follows, watch):
            continue
        key = r["group_id"] or r["id"]
        if key in seen_keys or rank.same_story(r["title"], seen_titles):
            continue
        out.append(r)
        seen_keys.add(key)
        seen_titles.append(r["title"])
    return out


def push_alerts(con, cfg):
    """Push high-importance new stories to ntfy (public ntfy.sh, same service the GOES alerts use).
    One push per story, not per outlet: a big event is reported by dozens of feeds, each scored 5 on its own, so without this a single IPO
    story produced 37 pushes in a day. alert_daily_max (config.toml, default 8) caps story pushes per local day."""
    topic = cfg.get("ntfy_topic")
    if not topic:
        return
    follows = [t[0] for t in con.execute("SELECT term FROM follows")]
    now = int(time.time())
    midnight = int(time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1)))
    sent_today = con.execute("SELECT count(*) FROM notif_log WHERE kind='story' AND ts>=?", (midnight,)).fetchone()[0]
    if sent_today >= cfg_cap(cfg):
        return
    recent_sent = [(r["gid"], r["title"]) for r in con.execute(
        "SELECT COALESCE(group_id,id) gid, title FROM items WHERE alerted=1 AND published>?", (now - 2 * 86400,))]
    cands = con.execute("SELECT id,group_id,title,summary,url,source,importance,tags FROM items WHERE alerted=0 AND enriched=2 "
                        "AND importance>=4 AND published>? AND source NOT IN (SELECT name FROM sources WHERE tune='muted') ORDER BY importance DESC, published DESC LIMIT 60",
                        (now - 2 * 86400,)).fetchall()
    watch = watched_sources(cfg)
    rows = pick_alerts(cands, sent_today, recent_sent, cfg, follows, watch)
    for r in rows:
        try:
            import notifier
            body = (r["summary"] or r["source"])[:300]
            if r["source"] in watch and r["importance"] < cfg.get("alert_min_importance", 5):
                body = f"{r['source']}: {body}"   # a watched-source alert: say where it came from
            notifier.send(cfg, "story", r["title"], body, con, click=r["url"], tags=["robot_face"])
            con.execute("UPDATE items SET alerted=1 WHERE id=?", (r["id"],))
            con.commit()
            print("alerted:", r["title"][:80])
        except Exception as ex:
            print(f"ntfy failed: {ex}", file=sys.stderr)
            break


def daily_lesson(con, use_llm):
    if not use_llm:
        return
    try:
        learn.ensure_lesson(con)
    except Exception as ex:
        print(f"lesson failed: {ex}", file=sys.stderr)
    for name, fn in (("takeaways", learn.ensure_takeaways), ("what's new", learn.ensure_whatsnew), ("audio briefing", learn.ensure_audio), ("glossary prerequisites", lambda c: __import__("coach").ensure_prereqs(c)), ("weekly learning recap", lambda c: __import__("coach").ensure_weekly(c)), ("predictions", lambda c: __import__("predictions").ensure_daily(c)), ("self loop", lambda c: __import__("selfimprove").ensure_daily(c)), ("change ledger", lambda c: __import__("ledger").settle(c)), ("weekly self-report", lambda c: __import__("selfreport").ensure_weekly(c))):
        try:
            n = fn(con)
            if n:
                print(f"{name}: {n}")
        except Exception as ex:
            print(f"{name} failed: {ex}", file=sys.stderr)
    try:
        n = learn.ensure_jargon(con)
        if n:
            print(f"glossary: +{n} terms")
    except Exception as ex:
        print(f"jargon failed: {ex}", file=sys.stderr)
    self_improvement(con)


def self_improvement(con):
    """Once a day, in this order: settle trial follows, retrain the taste model, queue the stories worth rating, snapshot the learning metrics.
    Each step is independent and may fail without stopping the others (this runs inside the every-30-minutes enrich job, so a day marker keeps it to one run)."""
    day = time.strftime("%Y-%m-%d")
    if (con.execute("SELECT v FROM meta WHERE k='self-improve-day'").fetchone() or [""])[0] == day:
        return
    con.execute("INSERT OR REPLACE INTO meta VALUES('self-improve-day', ?)", (day,))
    con.commit()   # claim the day first: llm/log writes use their own connections, and a crash must not repeat the whole thing every 30 minutes

    def retrain(c):
        import taste
        r = taste.train(c)
        taste.save(r)
        return f"AUC {r['auc'] if r['auc'] is None else round(r['auc'], 2)}, {r['status']}"
    import learning, outcomes, teach
    for name, fn in (("trial follows", lambda c: [f"{t} {v}" for t, v, _ in outcomes.settle_trials(c) if v != "trial"]), ("taste model", retrain), ("rating queue", teach.run), ("learning snapshot", lambda c: learning.snapshot(c))):
        try:
            res = fn(con)
            if res:
                print(f"{name}: {res}")
        except Exception as ex:
            print(f"{name} failed: {type(ex).__name__}: {ex}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=150)
    a = ap.parse_args()
    con = db.connect()
    use_llm = bool(llm.api_key())
    budget = tomllib.load(open(db.ROOT / "config.toml", "rb")).get("monthly_budget_usd")
    if use_llm and budget:
        t = time.localtime()
        start = int(time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, -1)))
        spent = con.execute("SELECT COALESCE(sum(cost_usd),0) FROM usage WHERE ts>=?", (start,)).fetchone()[0]
        if spent >= budget:
            print(f"monthly budget ${budget} reached (${spent:.2f}): keyword fallback", file=sys.stderr)
            use_llm = False
    todo = "enriched<2" if use_llm else "enriched=0"   # keyword-only rows get upgraded once a key exists
    cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    rows = con.execute(f"SELECT * FROM items WHERE {todo} ORDER BY published DESC LIMIT ?", (a.limit,)).fetchall()
    if not rows:
        push_alerts(con, cfg)
        daily_lesson(con, use_llm)
        return
    if not use_llm:
        print("no API key: using keyword fallback (put key in ~/hamai/api-key.txt)", file=sys.stderr)
    tin = tout = 0
    try:
        import costcheck
        variant = costcheck.chosen("scorer", "standard") if use_llm else "standard"
    except Exception:
        variant = "standard"
    leads = prefetch_leads(rows) if use_llm and variant != "no-article" else {}
    if leads:
        print(f"article text added for {len(leads)} of {len(rows)} stories with thin feed text")
    for i in range(0, len(rows), 15):
        batch = rows[i:i + 15]
        results = {}
        if use_llm:
            prompt = build_prompt(batch, leads)
            try:
                arr, usage = llm.ask_json(system_for(variant), prompt, purpose="enrich", effort="low")
                tin += usage.get("input_tokens", 0)
                tout += usage.get("output_tokens", 0)
                results = {int(o["i"]): o for o in arr}
            except Exception as ex:
                print(f"LLM batch failed: {ex}", file=sys.stderr)
                continue   # leave enriched=0 so it retries next run
        for n, r in enumerate(batch):
            o = results.get(n) or fallback(r)
            if not o.get("relevant", True) and r["kind"] != "added":   # links you add yourself are never auto-removed
                con.execute("INSERT INTO dropped(source, ts) VALUES(?,?)", (r["source"], int(time.time())))   # remembered so the tuner can see noisy feeds
                con.execute("DELETE FROM items WHERE id=?", (r["id"],))
                continue
            cat = o.get("category") if o.get("category") in CATEGORIES else "other"
            imp = max(0, min(5, int(o.get("importance") or 0)))
            tags = [re.sub(r"[^a-z0-9.+\- ]", "", str(t).lower())[:24] for t in (o.get("tags") or [])][:4]
            lvl = o.get("level")
            lvl = lvl if isinstance(lvl, int) and 1 <= lvl <= 3 else (3 if r["kind"] == "research" else 0)
            con.execute("UPDATE items SET summary=?, category=?, tags=?, importance=?, enriched=?, level=?, status=?, reason=? WHERE id=?",
                        (str(o.get("summary") or "")[:500], cat, json.dumps(tags), imp, 2 if use_llm else 1, lvl,
                         clean_status(o, r["kind"]) if use_llm else "", clean_reason(o) if use_llm else "", r["id"]))
        con.commit()
    print(f"enriched {len(rows)} items; tokens in={tin} out={tout}")
    if use_llm:
        push_alerts(con, cfg)
    daily_lesson(con, use_llm)


if __name__ == "__main__":
    main()
    try:   # keep the search-by-meaning index current (a no-op when nothing is new; never blocks enrichment)
        import semantic
        n = semantic.index_new(db.connect(), 200)
        if n:
            print(f"semantic: embedded {n} stories")
    except Exception as ex:
        print(f"semantic index skipped: {ex}", file=sys.stderr)
