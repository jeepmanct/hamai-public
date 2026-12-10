#!/usr/bin/env python3
"""FCC rulemaking tracker for the amateur service: dockets, their official actions, comment deadlines and recent filings.

  fcc.py [--dry]     cron: daily. Refreshes the watchlist and pushes on new actions, ARRL filings and deadlines a week out.

Where the watchlist comes from (all free):
  - Federal Register API: every document touching 47 CFR Part 97 (the amateur rules) in the last 3 years; their docket numbers.
  - FCC ECFS: dockets where ARRL itself filed in the last 2 years (ARRL files where it matters to hams), and amateur
    proceedings (petitions like RM-11828).
  - fcc-watch.json (optional, by hand): {"add": ["RM-11999", "25-217"], "hide": ["13-84"]}.
For each docket: the Federal Register documents (NPRMs, rules, comment and reply deadlines) and the latest ECFS filings.
ECFS uses api.data.gov; set data_gov_key in config.toml for 1,000 requests/hour, else the shared DEMO_KEY (10/hour) is used and
only a few dockets' filings are refreshed per run, in rotation.
"""
import json
import re
import sys
import time
import tomllib
from datetime import date, datetime, timedelta

import requests

import db

UA = {"User-Agent": "hamai/0.1 (personal ham radio news reader)"}
FR = "https://www.federalregister.gov/api/v1/documents.json"
ECFS = "https://publicapi.fcc.gov/ecfs"
ARRL = "ARRL, The National Association for Amateur Radio"
FR_FIELDS = ["title", "type", "docket_ids", "comments_close_on", "publication_date", "html_url", "abstract", "document_number", "action", "dates"]
DOCKET_URL = "https://www.fcc.gov/ecfs/search/docket-detail/{}"
SCHEMA = """
CREATE TABLE IF NOT EXISTS fcc_dockets (name TEXT PRIMARY KEY, title TEXT, why TEXT, first_seen INTEGER, last_activity TEXT,
  arrl_last TEXT, next_deadline TEXT, deadline_kind TEXT, filings_checked INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS fcc_events (docket TEXT NOT NULL, day TEXT NOT NULL, kind TEXT NOT NULL, title TEXT, who TEXT, url TEXT NOT NULL,
  extra TEXT, PRIMARY KEY (docket, url));
"""


def ensure(con):
    con.executescript(SCHEMA)


def norm_docket(s):
    """'WT Docket No. 16-239' -> '16-239'; 'RM-11708' -> 'RM-11708'; 'IB Docket Nos. 18-313, 22-271' -> ['18-313', '22-271']; FCC/FR ids -> []."""
    s = str(s)
    out = re.findall(r"\bRM-\d{4,5}\b", s)
    if re.search(r"\bDocket", s, re.I):
        out += re.findall(r"\b\d{2}-\d{1,4}\b", s)
    return out


def _get(url, params, timeout=30):
    r = requests.get(url, params=params, headers=UA, timeout=timeout)
    r.raise_for_status()
    return r.json()


def fr_part97(years=3):
    """Federal Register documents that touch 47 CFR Part 97, newest first."""
    since = (date.today() - timedelta(days=365 * years)).isoformat()
    params = [("per_page", 100), ("order", "newest"), ("conditions[cfr][title]", 47), ("conditions[cfr][part]", 97),
              ("conditions[publication_date][gte]", since)] + [("fields[]", f) for f in FR_FIELDS]
    return _get(FR, params).get("results", [])


def fr_docket(name):
    """Federal Register documents for one docket (FR searches the docket text as given)."""
    term = name if name.startswith("RM-") else f"Docket No. {name}"
    params = [("per_page", 20), ("order", "newest"), ("conditions[agencies][]", "federal-communications-commission"),
              ("conditions[docket_id]", term)] + [("fields[]", f) for f in FR_FIELDS]
    return _get(FR, params).get("results", [])


def deadlines(doc):
    """(comments, replies) dates from an FR document: comments_close_on, and 'reply comments are due on or before Month D, YYYY' in dates."""
    c = doc.get("comments_close_on")
    m = re.search(r"[Rr]eply comments (?:are )?due (?:on or before )?([A-Z][a-z]+ \d{1,2}, \d{4})", doc.get("dates") or "")
    r = None
    if m:
        try:
            r = datetime.strptime(m.group(1), "%B %d, %Y").date().isoformat()
        except ValueError:
            r = None
    return c, r


def ecfs_filings(key, **params):
    return _get(f"{ECFS}/filings", {"api_key": key, "sort": "date_disseminated,DESC", "limit": params.pop("limit", 25), **params}).get("filing", [])


def ecfs_amateur_proceedings(key):
    return _get(f"{ECFS}/proceedings", {"api_key": key, "q": "amateur", "sort": "date_proceeding_created,DESC", "limit": 25}).get("proceeding", [])


def filing_event(f, docket):
    who = ", ".join(x.get("name", "") for x in (f.get("filers") or [])[:2])
    kind = (f.get("submissiontype") or {}).get("description") or (f.get("submissiontype") or {}).get("short") or "Filing"
    docs = f.get("documents") or []
    url = docs[0].get("src") if docs and docs[0].get("src") else f"https://www.fcc.gov/ecfs/search/search-filings/filing/{f.get('id_submission')}"
    return {"docket": docket, "day": (f.get("date_disseminated") or f.get("date_received") or "")[:10], "kind": "filing",
            "title": kind.title(), "who": who, "url": url}


def _key(cfg):
    return cfg.get("data_gov_key") or "DEMO_KEY"


def refresh(con, cfg, now=None, ecfs_budget=None):
    """Update the watchlist and events. Returns {'new': [events added], 'errors': [...]}."""
    ensure(con)
    now = now or int(time.time())
    key = _key(cfg)
    budget = ecfs_budget if ecfs_budget is not None else (40 if key != "DEMO_KEY" else 6)   # DEMO_KEY: 10 requests an hour, shared
    errors, found = [], {}   # docket -> (title, why)
    try:
        watch = json.load(open(db.ROOT / "fcc-watch.json"))
    except (OSError, ValueError):
        watch = {}
    fr_docs = {}
    try:
        for d in fr_part97():
            for x in d.get("docket_ids") or []:
                for n in norm_docket(x):
                    found.setdefault(n, (d["title"], "Federal Register: amends Part 97"))
                    fr_docs.setdefault(n, []).append(d)
    except Exception as ex:
        errors.append(f"federal register: {type(ex).__name__}")
    since2y = (date.today() - timedelta(days=730)).isoformat()
    try:
        budget -= 1
        for f in ecfs_filings(key, **{"filers.name": ARRL, "limit": 40}):
            day = (f.get("date_disseminated") or "")[:10]
            if day < since2y:
                continue
            for p in f.get("proceedings") or []:
                n = p.get("name") or ""
                if not re.fullmatch(r"\d{2}-\d{1,4}|RM-\d{4,5}", n):
                    continue
                found.setdefault(n, (p.get("description") or "", "ARRL filed here"))
                con.execute("UPDATE fcc_dockets SET arrl_last=max(COALESCE(arrl_last,''), ?) WHERE name=?", (day, n))
                ev = filing_event(f, n)
                if con.execute("INSERT OR IGNORE INTO fcc_events(docket,day,kind,title,who,url) VALUES(?,?,?,?,?,?)",
                               (n, ev["day"], "filing", ev["title"], ev["who"], ev["url"])).rowcount:
                    found[n] = found[n]
    except Exception as ex:
        errors.append(f"ecfs arrl: {type(ex).__name__}")
    try:
        budget -= 1
        for p in ecfs_amateur_proceedings(key):
            n, created = p.get("name") or "", (p.get("date_proceeding_created") or "")[:10]
            if created >= since2y and re.fullmatch(r"\d{2}-\d{1,4}|RM-\d{4,5}", n):
                found.setdefault(n, (p.get("description") or "", "Amateur proceeding"))
    except Exception as ex:
        errors.append(f"ecfs proceedings: {type(ex).__name__}")
    for n in watch.get("add", []):
        found.setdefault(str(n), ("", "You added it"))
    new = []
    for n, (title, why) in found.items():
        cur = con.execute("SELECT * FROM fcc_dockets WHERE name=?", (n,)).fetchone()
        if not cur:
            con.execute("INSERT INTO fcc_dockets(name,title,why,first_seen) VALUES(?,?,?,?)", (n, title[:240], why, now))
        elif title and not cur["title"]:
            con.execute("UPDATE fcc_dockets SET title=? WHERE name=?", (title[:240], n))
    con.execute("UPDATE fcc_dockets SET hidden=0")
    for n in watch.get("hide", []):
        con.execute("UPDATE fcc_dockets SET hidden=1 WHERE name=?", (str(n),))
    con.commit()
    # Federal Register actions per docket (FR has no strict rate limit)
    for d in con.execute("SELECT name FROM fcc_dockets WHERE hidden=0").fetchall():
        n = d["name"]
        try:
            docs = fr_docs.get(n) or fr_docket(n)
        except Exception as ex:
            errors.append(f"fr {n}: {type(ex).__name__}")
            continue
        for doc in docs:
            if n not in [x for s in doc.get("docket_ids") or [] for x in norm_docket(s)]:
                continue   # the FR docket search is fuzzy: keep only documents that really name this docket
            c, r = deadlines(doc)
            extra = json.dumps({"comments": c, "replies": r, "abstract": (doc.get("abstract") or "")[:600], "type": doc.get("type")})
            if con.execute("INSERT OR IGNORE INTO fcc_events(docket,day,kind,title,who,url,extra) VALUES(?,?,?,?,?,?,?)",
                           (n, doc["publication_date"], "fr", f"{doc.get('type') or 'Document'}: {doc['title']}", "Federal Register",
                            doc["html_url"], extra)).rowcount:
                new.append({"docket": n, "kind": "fr", "title": doc["title"], "type": doc.get("type"), "url": doc["html_url"], "day": doc["publication_date"]})
        time.sleep(0.3)
    # ECFS filings: a few dockets per run, least recently checked first
    for d in con.execute("SELECT name FROM fcc_dockets WHERE hidden=0 ORDER BY filings_checked LIMIT ?", (max(0, budget),)).fetchall():
        try:
            for f in ecfs_filings(key, **{"proceedings.name": d["name"], "limit": 15}):
                ev = filing_event(f, d["name"])
                con.execute("INSERT OR IGNORE INTO fcc_events(docket,day,kind,title,who,url) VALUES(?,?,?,?,?,?)",
                            (d["name"], ev["day"], "filing", ev["title"], ev["who"], ev["url"]))
            con.execute("UPDATE fcc_dockets SET filings_checked=? WHERE name=?", (now, d["name"]))
        except Exception as ex:
            errors.append(f"ecfs {d['name']}: {type(ex).__name__}")
            break   # most likely the rate limit: stop for this run
    summarize(con)
    con.commit()
    return {"new": new, "errors": errors}


def summarize(con, today=None):
    """Per docket: last activity day, the next open deadline (comments or replies) and the latest ARRL filing."""
    today = today or date.today().isoformat()
    for d in con.execute("SELECT name FROM fcc_dockets").fetchall():
        evs = con.execute("SELECT * FROM fcc_events WHERE docket=? ORDER BY day DESC", (d["name"],)).fetchall()
        last = evs[0]["day"] if evs else None
        nxt, kind = None, None
        for e in evs:
            if e["kind"] != "fr" or not e["extra"]:
                continue
            x = json.loads(e["extra"])
            for k, label in (("comments", "Comments due"), ("replies", "Reply comments due")):
                if x.get(k) and x[k] >= today and (nxt is None or x[k] < nxt):
                    nxt, kind = x[k], label
        arrl = max([e["day"] for e in evs if e["kind"] == "filing" and "ARRL" in (e["who"] or "")] or [None], key=lambda v: v or "")
        con.execute("UPDATE fcc_dockets SET last_activity=?, next_deadline=?, deadline_kind=?, arrl_last=COALESCE(?, arrl_last) WHERE name=?",
                    (last, nxt, kind, arrl, d["name"]))


def api(con=None, limit_events=12):
    """Tracker data for the Regulatory tab: dockets with an open deadline first, then by latest activity, each with its recent timeline."""
    con = con or db.connect()
    ensure(con)
    out = []
    for d in con.execute("SELECT * FROM fcc_dockets WHERE hidden=0 ORDER BY next_deadline IS NULL, next_deadline, last_activity DESC").fetchall():
        evs = [dict(e) for e in con.execute("SELECT day, kind, title, who, url, extra FROM fcc_events WHERE docket=? ORDER BY day DESC LIMIT ?",
                                            (d["name"], limit_events))]
        for e in evs:
            e["extra"] = json.loads(e["extra"]) if e["extra"] else {}
        n_filings = con.execute("SELECT count(*) FROM fcc_events WHERE docket=? AND kind='filing'", (d["name"],)).fetchone()[0]
        out.append({**dict(d), "url": DOCKET_URL.format(d["name"]), "events": evs, "filings_seen": n_filings})
    return {"dockets": out, "key": "data.gov" if _cfg().get("data_gov_key") else "DEMO_KEY"}


def _cfg():
    try:
        return tomllib.load(open(db.ROOT / "config.toml", "rb"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def alerts(con, cfg, new, today=None):
    """Push: a new Federal Register action on a watched docket, a new ARRL filing, and a deadline 7 days out (once each)."""
    import watch
    today = date.fromisoformat(today) if today else date.today()
    for e in new:
        if e["day"] >= (today - timedelta(days=10)).isoformat():   # the first run backfills years of documents: only push recent ones
            watch.notify(cfg, f"fcc:fr:{e['url']}", f"FCC {e['docket']}: {e.get('type') or 'new document'}", e["title"][:200], con,
                         tags=["scroll"], kind="story", click=e["url"])
    for e in con.execute("SELECT * FROM fcc_events WHERE kind='filing' AND who LIKE '%ARRL%' AND day>=?", ((today - timedelta(days=3)).isoformat(),)):
        watch.notify(cfg, f"fcc:arrl:{e['url']}", f"ARRL filed in FCC {e['docket']}", f"{e['title']} ({e['day']})", con, tags=["scroll"], kind="story", click=e["url"])
    for d in con.execute("SELECT * FROM fcc_dockets WHERE hidden=0 AND next_deadline IS NOT NULL"):
        days = (date.fromisoformat(d["next_deadline"]) - today).days
        if 0 <= days <= 7:
            watch.notify(cfg, f"fcc:due:{d['name']}:{d['next_deadline']}", f"FCC {d['name']}: {d['deadline_kind']} in {days} day{'s' if days != 1 else ''}",
                         f"{d['title'][:160]} (due {d['next_deadline']})", con, tags=["date"], kind="story", click=DOCKET_URL.format(d["name"]))


def main():
    dry = "--dry" in sys.argv
    cfg = _cfg()
    con = db.connect()
    res = refresh(con, cfg)
    n = con.execute("SELECT count(*) FROM fcc_dockets WHERE hidden=0").fetchone()[0]
    print(f"fcc: {n} dockets watched, {len(res['new'])} new Federal Register documents" + (f"; errors: {', '.join(res['errors'])}" if res["errors"] else ""))
    if not dry:
        alerts(con, cfg, res["new"])


if __name__ == "__main__":
    main()
