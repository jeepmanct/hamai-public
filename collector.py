#!/usr/bin/env python3
"""Pull amateur radio news from the feeds in sources.json into hamai.db (dedupes by URL).

  collector.py            fetch everything once (cron: every 30 min)
"""
import email.utils
import html
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import requests

import db

UA = "hamai/0.1 (personal reference tool)"
ATOM = "{http://www.w3.org/2005/Atom}"
TAG_RE = re.compile(r"<[^>]+>")
KEEP_DAYS = 120


def clean(s, n=600):
    s = html.unescape(TAG_RE.sub(" ", s or ""))
    return re.sub(r"\s+", " ", s).strip()[:n]


def parse_date(s):
    if not s:
        return int(time.time())
    s = s.strip()
    try:
        return int(email.utils.parsedate_to_datetime(s).timestamp())
    except Exception:
        pass
    try:
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except Exception:
        return int(time.time())


def parse_feed(text):
    root = ET.fromstring(text)
    out = []
    if root.tag == ATOM + "feed":
        for e in root.findall(ATOM + "entry"):
            link = ""
            for l in e.findall(ATOM + "link"):
                if l.get("rel", "alternate") == "alternate":
                    link = l.get("href", "")
                    break
            out.append((
                clean(e.findtext(ATOM + "title"), 300), link,
                e.findtext(ATOM + "published") or e.findtext(ATOM + "updated"),
                clean(e.findtext(ATOM + "summary") or e.findtext(ATOM + "content")
                      or e.findtext(".//{http://search.yahoo.com/mrss/}description"), 1500)))   # YouTube keeps its description in media:group
    else:
        for e in root.iter("item"):
            desc = clean(e.findtext("description"), 1500)
            out.append((
                clean(e.findtext("title"), 300) or desc[:140],   # Bluesky/Mastodon posts have no title: use the start of the post
                (e.findtext("link") or "").strip(),
                e.findtext("pubDate") or e.findtext("{http://purl.org/dc/elements/1.1/}date"),
                desc))
    return out


def fetch(feed):
    try:
        r = requests.get(feed["url"], headers={"User-Agent": UA}, timeout=25)
        r.raise_for_status()
        return feed, parse_feed(r.content), None
    except Exception as ex:
        return feed, [], str(ex)[:120]


def fetch_hn(cfg):
    """Hacker News stories matching the ham radio queries (hn_queries in sources.json), via the Algolia API."""
    since = int(time.time()) - 3 * 86400
    seen, out = set(), []
    for q in cfg.get("hn_queries", []):
        try:
            r = requests.get("https://hn.algolia.com/api/v1/search_by_date", headers={"User-Agent": UA}, timeout=20,
                             params={"query": q, "tags": "story", "hitsPerPage": 40,
                                     "numericFilters": f"created_at_i>{since},points>{cfg.get('hn_min_points', 60)}"})
            r.raise_for_status()
        except Exception as ex:
            print(f"FAIL HN {q}: {ex}", file=sys.stderr)
            continue
        for h in r.json()["hits"]:
            if h["objectID"] in seen or not h.get("title"):
                continue
            seen.add(h["objectID"])
            out.append((clean(h["title"], 300), h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}",
                        None,
                        f"{h['points']} points, {h.get('num_comments', 0)} comments on Hacker News",
                        h["created_at_i"]))
    return out


def fetch_html_source(src, con=None):
    """Sites without an RSS feed (html_sources): list links from an index page, read title/description from each new page."""
    out = []
    try:
        idx = requests.get(src["index"], headers={"User-Agent": UA}, timeout=25).text
        base = re.match(r"https?://[^/]+", src["index"]).group(0)
        # article links under the prefix: relative or absolute, any slug characters, optional trailing slash
        paths = list(dict.fromkeys(re.findall(r'href=["\'](?:https?://[^/"\']+)?(' + re.escape(src["prefix"]) + r'[A-Za-z0-9][A-Za-z0-9_.\-]+)/?["\'#?]', idx)))[:25]
        paths = [p for p in paths if not re.search(r"\.(png|jpe?g|svg|webp|gif|css|js|xml|pdf)$", p, re.I) and p.rstrip("/") != src["prefix"].rstrip("/")]
        own = con is None
        con = con or db.connect()   # collector.main passes its own connection: a second one cannot write while it holds the lock
        known_key = "html_known:" + src["name"]
        kr = con.execute("SELECT v FROM meta WHERE k=?", (known_key,)).fetchone()
        known = json.loads(kr[0]) if kr else []
        baseline = bool(src.get("undated")) and kr is None   # undated sites: first visit only records what is already there
        skip_row = con.execute("SELECT v FROM meta WHERE k='html_skip'").fetchone()
        skipped = json.loads(skip_row[0]) if skip_row else {}          # pages that had no publish date: look again in a day, not every run
        skipped = {u: t for u, t in skipped.items() if t > time.time() - 86400}
        for p in paths:
            url = base + p
            if con.execute("SELECT 1 FROM items WHERE url=?", (url,)).fetchone() or url in skipped or (src.get("undated") and url in known):
                continue
            pg = requests.get(url, headers={"User-Agent": UA}, timeout=25).text
            t = re.search(r"<title>(.*?)</title>", pg, re.S)
            d = re.search(r'<meta[^>]+(?:property="og:description"|name="description")[^>]+content="([^"]*)"', pg)
            dt = (re.search(r'"(?:datePublished|publishedOn|published_at|publishedAt|pubDate)"\s*:\s*"([^"]+)"', pg)
                  or re.search(r'<meta[^>]+(?:property|name)=["\'](?:article:published_time|og:published_time|date|publish[-_]date)["\'][^>]+content=["\']([^"\']+)', pg, re.I)
                  or re.search(r'<time[^>]+datetime=["\']([^"\']+)', pg, re.I))
            if not dt and not src.get("undated"):   # category/index pages carry no publish date; real articles do
                skipped[url] = time.time()
                continue
            title = re.sub(r"\s*[\\|]\s*[^\\|]*$", "", clean(t.group(1), 300)) if t else p
            if src.get("undated") and not dt:
                known.append(url)
                if baseline:
                    continue   # already on the site before we started watching: remember it, don't ingest it
                out.append((title, url, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), clean(d.group(1)) if d else ""))   # new since last look: dated first-seen
                continue
            out.append((title, url, dt.group(1), clean(d.group(1)) if d else ""))
        con.execute("INSERT OR REPLACE INTO meta VALUES('html_skip', ?)", (json.dumps(skipped),))
        if src.get("undated") and (known or not baseline):   # an empty first visit (outage) must not end the baseline phase
            con.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (known_key, json.dumps(known[-600:])))
        if own:
            con.commit()
            con.close()
    except Exception as ex:
        print(f"FAIL {src['name']}: {ex}", file=sys.stderr)
    return out


def fetch_github(cfg):
    """Newly created, fast-starring repos for the configured topics (GitHub search API, unauthenticated)."""
    since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 7 * 86400))
    seen, out = set(), []
    topics = cfg.get("github_topics", [])
    if len(topics) > 5:   # rotate: 5 topics a run keeps us under the anonymous search limit; every topic is still covered in about an hour
        start = int(time.time() // 1800) * 5 % len(topics)
        topics = [topics[(start + i) % len(topics)] for i in range(5)]
    for topic in topics:
        try:
            r = requests.get("https://api.github.com/search/repositories", headers={"User-Agent": UA}, timeout=20,
                             params={"q": f"topic:{topic} created:>{since} stars:>={cfg.get('github_min_stars', 200)}",
                                     "sort": "stars", "per_page": 8})
            r.raise_for_status()
        except Exception as ex:
            print(f"FAIL GitHub {topic}: {ex}", file=sys.stderr)
            continue
        for h in r.json().get("items", []):
            if h["html_url"] in seen:
                continue
            seen.add(h["html_url"])
            out.append((clean(f"{h['full_name']}: {h.get('description') or ''}", 300), h["html_url"],
                        h["created_at"], f"{h['stargazers_count']} stars in its first week. {h.get('language') or ''}"))
        time.sleep(4)   # unauthenticated search allows 10 requests/minute
    return out


AI_RE = re.compile(r"\bham\b|\bhams\b|amateur radio|ham radio|\barrl\b|\brsgb\b|\bwia\b|\brac\b|\biaru\b|\bqso\b|\bdx(ped|pedition|cc)?\b|"
                   r"\bft[48]\b|wsjt|\bpota\b|\bsota\b|\bcw\b|morse|\bhf\b|\bvhf\b|\buhf\b|\b(160|80|60|40|30|20|17|15|12|10|6|2)\s?m(eter|etre)?s?\b|"
                   r"70\s?cm|transceiver|antenna|repeater|\bdmr\b|d-star|\bc4fm\b|winlink|\baprs\b|propagation|sunspot|solar flux|\bamsat\b|ariss|"
                   r"call ?sign|\bicom\b|yaesu|kenwood|elecraft|flexradio|\bsdr\b|\bqrp\b|hamfest|field day|\bares\b|\braces\b|skywarn", re.I)


def ai_related(title, snip):
    """Cheap pre-filter for broad news feeds (ai_only: true in sources.json) so non-ham stories never reach the (paid) scoring step."""
    return bool(AI_RE.search(title + " " + (snip or "")[:300]))


def store(con, name, kind, entries, now, per_feed=40, ai_only=False, since=0, skip="", only=""):
    """Insert the newest per_feed entries that are inside the retention window (ai_only: skip headlines with no ham radio keyword; the key keeps its old name;
    skip: a regex, and titles it matches are left out, e.g. "^Re:" replies on a mailing list)."""
    rows = []
    skip_re = re.compile(skip, re.I) if skip else None
    only_re = re.compile(only, re.I) if only else None   # only: keep entries whose title or summary matches (broad science journals)
    for e in entries:
        title, url, date, snip = e[:4]
        if not title or not url or not url.lower().startswith(("http://", "https://")):   # feed text is untrusted: no javascript:/data: links
            continue
        if ai_only and not ai_related(title, snip):
            continue
        if skip_re and skip_re.search(title):
            continue
        if only_re and not only_re.search(title + " " + (snip or "")[:400]):
            continue
        rows.append((e[4] if len(e) > 4 else parse_date(date), title, url, snip))
    rows.sort(reverse=True)
    added = 0
    for pub, title, url, snip in rows[:per_feed]:
        pub = min(pub, now)
        if pub < now - KEEP_DAYS * 86400 or pub < since:
            continue
        existed = con.execute("SELECT 1 FROM items WHERE url=?", (url,)).fetchone() is not None
        con.execute(
            "INSERT INTO items(url,title,source,kind,published,fetched,snippet) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(url) DO UPDATE SET snippet=excluded.snippet WHERE items.snippet='' AND excluded.snippet!=''",   # fills descriptions we used to miss
            (url, title, name, kind, pub, now, snip))
        added += 0 if existed else 1
    return added


def record(con, name, kind, now, err="", count=0, new=0):
    """Per-source health for the admin tab."""
    con.execute("INSERT INTO sources(name,kind,last_run,last_ok,last_error,last_count,last_new) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET kind=excluded.kind, last_run=excluded.last_run, "
                "last_ok=CASE WHEN excluded.last_error='' THEN excluded.last_run ELSE last_ok END, "
                "last_error=excluded.last_error, last_count=excluded.last_count, last_new=excluded.last_new, "
                "fails=CASE WHEN excluded.last_error='' THEN 0 ELSE fails+1 END",
                (name, kind, now, now if not err else None, err, count, new))
    con.commit()   # end each source's write transaction here: the run fetches the next sources over the network, and holding the lock meanwhile blocked the web app and other jobs for minutes


RATE_LIMITED = re.compile(r"\b429\b|Too Many Requests", re.I)
BACKOFF_S = 12 * 3600


def due(feed, now):
    """Slow feeds (Reddit throttles anonymous readers) carry "every": N and "slot": k, meaning one fetch every N half-hour runs, on run k of N,
    so each is polled alone and rarely instead of in a burst."""
    return not feed.get("every") or int(now // 1800) % int(feed["every"]) == int(feed.get("slot", 0))


def main():
    cfg = json.load(open(db.ROOT / "sources.json"))
    con = db.connect()
    now = int(time.time())
    new = 0
    try:
        import retire   # feeds that stayed muted for weeks with nothing from you are no longer fetched (retire.py)
        gone = retire.retired_names(con)
    except Exception:
        gone = set()
    row = con.execute("SELECT v FROM meta WHERE k='backoff'").fetchone()
    backoff = {k: v for k, v in (json.loads(row[0]) if row else {}).items() if v > now}   # sites that said "too many requests": leave them alone a while
    with ThreadPoolExecutor(6) as pool:
        for feed, entries, err in pool.map(fetch, [f for f in cfg["feeds"] if due(f, now) and f["name"] not in gone and f["name"] not in backoff]):
            if err and RATE_LIMITED.search(err):
                backoff[feed["name"]] = now + BACKOFF_S
                err = f"rate-limited by the site (429): next try in {BACKOFF_S // 3600} h or later"
            if err:
                print(f"FAIL {feed['name']}: {err}", file=sys.stderr)
                record(con, feed["name"], feed["kind"], now, err=err)
                if feed.get("optional"):   # a source that is allowed to fail (rate-limited): keep the error text, never raise the failing-source alert
                    con.execute("UPDATE sources SET fails=0 WHERE name=?", (feed["name"],))
                    con.commit()
                continue
            added = store(con, feed["name"], feed["kind"], entries, now, per_feed=int(feed.get("max", 40)), ai_only=bool(feed.get("ai_only")),
                         since=parse_date(feed["since"] + "T00:00:00Z") if feed.get("since") else 0, skip=feed.get("skip", ""), only=feed.get("only", ""))
            record(con, feed["name"], feed["kind"], now, count=len(entries), new=added)
            backoff.pop(feed["name"], None)
            new += added
            print(f"{feed['name']}: {len(entries)} entries, {added} new")
    con.execute("INSERT OR REPLACE INTO meta VALUES('backoff', ?)", (json.dumps(backoff),))
    con.commit()
    if cfg.get("hn_queries"):
        n = store(con, "Hacker News", "community", fetch_hn(cfg), now, per_feed=60)
        record(con, "Hacker News", "community", now, new=n)
        print(f"Hacker News: {n} new")
        new += n
    if cfg.get("github_topics"):
        n = store(con, "GitHub new repos", "code", fetch_github(cfg), now, per_feed=20)
        record(con, "GitHub new repos", "code", now, new=n)
        print(f"GitHub new repos: {n} new")
        new += n
    for src in cfg.get("web_sources", []):   # sites with no feed (webnews.py)
        if src["name"] in gone or not due(src, now):
            continue
        import webnews
        entries, err = webnews.fetch(src)
        added = store(con, src["name"], src["kind"], entries, now, per_feed=int(src.get("max", 10)))
        record(con, src["name"], src["kind"], now, err=err, count=len(entries), new=added)
        new += added
        print(f"FAIL {src['name']}: {err}" if err else f"{src['name']}: {len(entries)} entries, {added} new", file=sys.stderr if err else sys.stdout)
    for src in cfg.get("html_sources", []):
        if src["name"] in gone:
            continue
        n = store(con, src["name"], src["kind"], fetch_html_source(src, con), now,
                  since=parse_date(src["since"] + "T00:00:00Z") if src.get("since") else 0)
        record(con, src["name"], src["kind"], now, new=n)
        print(f"{src['name']}: {n} new")
        new += n
    con.execute("DELETE FROM items WHERE saved=0 AND published < ?", (now - KEEP_DAYS * 86400,))
    con.execute("INSERT OR REPLACE INTO meta VALUES('last_collect', ?)", (str(now),))
    con.commit()
    print(f"done, {new} new")


if __name__ == "__main__":
    main()
