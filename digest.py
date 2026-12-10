#!/usr/bin/env python3
"""Daily TLDR-style ham radio digest by email (SMTP settings in mail.conf, password in mail-password.txt).

  digest.py --if-due        cron mode: once per day from send_time (US Eastern) for 3 hours
  digest.py --out x.eml     build and save instead of sending
  digest.py --force         send now
"""
import argparse
import datetime as dt
import html
import json
import smtplib
import sys
import ssl
import time
import tomllib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from zoneinfo import ZoneInfo

import db

MAIL_DIR = db.ROOT
LOCAL = ZoneInfo("America/New_York")
STATE = db.ROOT / ".digest-sent"
STATE_WEEKLY = db.ROOT / ".digest-weekly-sent"


def pick(con, n, days=None, personal=True):
    since = int(time.time()) - (days * 86400 if days else 26 * 3600)
    follows = [t[0] for t in con.execute("SELECT term FROM follows")] if personal else []   # subscribers do not get the owner's follows
    rows = con.execute("SELECT * FROM items WHERE published>=? AND (group_id IS NULL OR group_id=id) "
                       "AND source NOT IN (SELECT name FROM sources WHERE tune='muted') ORDER BY importance+COALESCE(boost,0)+COALESCE(fb,0) DESC, published DESC LIMIT 120", (since,)).fetchall()
    try:   # catch same-news repeats the 3-hourly pass missed, among the stories about to be chosen from
        import dedupe
        if dedupe.merge_top(con, rows[:40]):
            rows = con.execute("SELECT * FROM items WHERE published>=? AND (group_id IS NULL OR group_id=id) "
                               "AND source NOT IN (SELECT name FROM sources WHERE tune='muted') "
                               "ORDER BY importance+COALESCE(boost,0)+COALESCE(fb,0) DESC, published DESC LIMIT 120", (since,)).fetchall()
    except Exception as ex:
        print(f"digest dedupe skipped: {ex}", file=sys.stderr)
    boosted = {r[0] for r in con.execute("SELECT name FROM sources WHERE tune='boost'")}
    out = []
    for r in rows:
        d = dict(r, tags=json.loads(r["tags"] or "[]"))
        d["rank"] = r["importance"] + (r["boost"] or 0) + (r["fb"] or 0) + (1 if r["source"] in boosted else 0)
        d["following"] = any(t in (r["title"] + " " + " ".join(d["tags"])).lower() for t in follows)
        out.append(d)
    out.sort(key=lambda d: (not d["following"], -d["rank"], -d["published"]))   # followed topics first
    return out[:n]


def week_extras(con):
    """Weekly-only block: busiest topics and most-mentioned products from the catalog."""
    since = int(time.time()) - 7 * 86400
    tags = {}
    for (t,) in con.execute("SELECT tags FROM items WHERE published>=?", (since,)):
        for x in json.loads(t or "[]"):
            tags[x] = tags.get(x, 0) + 1
    n = con.execute("SELECT count(*) FROM items WHERE published>=?", (since,)).fetchone()[0]
    return n, sorted(tags.items(), key=lambda kv: -kv[1])[:8]


def follow_block(con, terms, days, exclude, tl, limit=5):
    """A subscriber's own section: the best recent stories (3+ stars) that mention a topic they follow on their share link, skipping ones
    already in the main list. Returns (text, html) or ('', '')."""
    if not terms:
        return "", ""
    rows = con.execute("SELECT id, title, url, source, summary, tags, importance FROM items WHERE published>? AND importance>=3 "
                       "AND (group_id IS NULL OR group_id=id) ORDER BY importance DESC, published DESC LIMIT 600",
                       (int(time.time()) - days * 86400,)).fetchall()
    out = []
    for r in rows:
        if r["id"] in exclude:
            continue
        try:
            tags = json.loads(r["tags"] or "[]")
        except ValueError:
            tags = []
        text = (r["title"] + " " + " ".join(tags)).lower()
        hit = next((t for t in terms if t in text), None)
        if hit:
            out.append((hit, r))
        if len(out) >= limit:
            break
    if not out:
        return "", ""
    txt = "\nOn topics you follow:\n" + "\n".join(f"- {r['title']} (#{h})\n  {tl(r)}" for h, r in out) + "\n"
    htm = ('<p style="background:#eef7ee;border-radius:8px;padding:10px 12px;color:#344054"><b>On topics you follow</b><br>'
           + "<br>".join(f'<a href="{html.escape(tl(r))}" style="color:#1a1d23">{html.escape(r["title"])}</a> '
                         f'<span style="color:#667085;font-size:12px">#{html.escape(h)} · {html.escape(r["source"])}</span>' for h, r in out) + "</p>")
    return txt, htm


def rate_block(con, public_url=""):
    """('text', 'html') for the daily 'rate three stories' prompt, or ('', '') once the answer key is big enough. Titles only: the scorer's score is never shown, so it cannot anchor you."""
    import coach
    ids = coach.rate_stories(con)
    if not ids:
        return "", ""
    answered = con.execute("SELECT count(*) FROM gold WHERE score IS NOT NULL").fetchone()[0]
    levels = con.execute("SELECT count(*) FROM level_gold").fetchone()[0]
    titles = [r["title"] for i in ids for r in [con.execute("SELECT title FROM items WHERE id=?", (i,)).fetchone()] if r]
    if not titles:
        return "", ""
    link = (public_url.rstrip("/") + "/#rate") if public_url else ""
    prog = f"{answered} of {coach.RATE_ENOUGH} stories rated, {levels} of {coach.RATE_ENOUGH // 4} difficulty labels"
    txt = ("\nA minute for the answer key (" + prog + "):\n" + "\n".join(f"- {t}" for t in titles)
           + "\nGive each a 1-5 for how important it is and 1-3 for how hard it is to follow." + (f" {link}" if link else "") + "\n")
    htm = ('<p style="background:#fff4e5;border-radius:8px;padding:10px 12px;color:#344054"><b>A minute for the answer key</b> '
           f'<span style="color:#667085;font-size:12px">({html.escape(prog)})</span><br>'
           + "<br>".join(html.escape(t) for t in titles)
           + '<br><span style="font-size:13px">Give each a 1-5 for how important it is and 1-3 for how hard it is to follow.</span>'
           + (f' <a href="{html.escape(link)}" style="color:#1a1d23;font-weight:600">Rate them</a>' if link else "") + "</p>")
    return txt, htm


def build(cfg, weekly=False, sub=None, web=False, web_id=None):
    """web=True builds the shareable browser copy: generic ranking, direct links, no per-person footer."""
    con = db.connect()
    topics = set((sub or {}).get("topics") or [])   # subscriber's chosen categories; empty = everything
    items = pick(con, (cfg.get("top_n", 12) + (6 if weekly else 0)) * (4 if topics else 1), days=7 if weekly else None,
                 personal=sub is None and not web)
    if topics:
        items = [i for i in items if i["category"] in topics][:cfg.get("top_n", 12) + (6 if weekly else 0)]
    mine = sub is None and not web and not weekly   # the owner's daily email is the long one (dailyplus.py)
    sections, more = [], []
    if mine:
        try:
            import dailyplus
            top, sections, more = dailyplus.plan(con, cfg)
            items = top or items
        except Exception as ex:
            print(f"digest: long layout skipped: {ex}", file=sys.stderr)
            sections, more = [], []
    today = dt.datetime.now(LOCAL).strftime("%A, %B %-d")
    scored = any(i["importance"] for i in items)
    lines, body = [], []
    tl = (lambda i: __import__("share").tracked_url(i["id"])) if sub else (lambda i: i["url"])   # subscriber links are counted
    def story(i):
        stars = "★" * i["importance"] + " " if i["importance"] else ""
        tags = ("Following · " if i.get("following") else "") + " ".join("#" + t for t in i["tags"])
        return (f"{stars}{i['title']}\n  {i['summary'] or i['snippet'][:200]}\n  {i['source']} {tags}\n  {tl(i)}\n",
                f'<p style="margin:0 0 16px"><span style="color:#d97706">{stars}</span>'
                f'<a href="{html.escape(tl(i))}" style="font-weight:600;color:#1a1d23;text-decoration:none">{html.escape(i["title"])}</a><br>'
                f'<span style="color:#344054">{html.escape(i["summary"] or i["snippet"][:200])}</span><br>'
                f'<span style="color:#667085;font-size:12px">{html.escape(i["source"])} {html.escape(tags)}</span></p>')
    for i in items:
        t, m = story(i)
        lines.append(t)
        body.append(m)
    if sections or more:
        t, m = dailyplus.tail(sections, more, story)
        lines += t
        body += m
    link = "" if web else cfg.get("public_url", "")
    unsub, viewlink = "", ""
    if sub:   # subscriber copy: link into the public site via the share link they signed up through (if it still exists)
        import share
        link = ""
        via = next((l for l in share.links() if l["id"] == sub.get("via")), None)
        if via and share.base_url():
            link = f"{share.base_url()}/s/{via['token']}/"
        # a mailing-list address gets no unsubscribe link: any member could use it to remove the whole list
        unsub = "" if sub.get("list") else share.unsubscribe_url(sub["email"])
        if web_id:
            viewlink = share.web_url(web_id)
    head, extra_txt, extra_html = "Ham radio digest", "", ""
    if weekly:
        n, tags = week_extras(con)
        head = "Week in ham radio"
        extra_txt = f"\nThis week: {n} stories collected. Busiest topics: " + ", ".join(f"#{t} ({c})" for t, c in tags) + ".\n"
        extra_html = (f'<p style="background:#eef0ff;border-radius:8px;padding:10px 12px;color:#344054">'
                      f'<b>{n}</b> stories collected this week.<br>Busiest topics: '
                      + html.escape(", ".join(f"#{t} ({c})" for t, c in tags)) + "</p>")
    since_day = time.strftime("%Y-%m-%d", time.localtime(time.time() - 7 * 86400))
    picks = con.execute("SELECT i.id, i.title, i.url, sum(c.n) n FROM clicks c JOIN items i ON i.id=c.item_id WHERE c.day>=? "
                        "GROUP BY c.item_id HAVING n>=2 ORDER BY n DESC LIMIT 3", (since_day,)).fetchall()
    try:   # stories that share-link viewers thumbed up or saved count too (three opens' worth each)
        import share
        liked = {c["id"]: c["n"] for c in share.liked_stories(con, 12)}
        if liked:
            tally = {p["id"]: p["n"] for p in picks}
            for i, c in liked.items():
                tally[i] = tally.get(i, 0) + 3 * c
            best = [i for i, n in sorted(tally.items(), key=lambda kv: -kv[1]) if n >= 2][:3]
            if best:
                picks = con.execute(f"SELECT id, title, url FROM items WHERE id IN ({','.join('?' * len(best))})", best).fetchall()
                picks = sorted(picks, key=lambda r: best.index(r["id"]))
    except Exception:
        pass
    if picks:
        extra_txt += "\nReaders' picks this week:\n" + "\n".join(f"- {p['title']} ({tl(p)})" for p in picks) + "\n"
        extra_html += ('<p style="background:#eef7ee;border-radius:8px;padding:10px 12px;color:#344054"><b>Readers\' picks this week</b><br>'
                       + "<br>".join(f'<a href="{html.escape(tl(p))}" style="color:#1a1d23">{html.escape(p["title"])}</a>' for p in picks) + "</p>")
    if sub and not web:   # subscriber copy: topics they follow on the share link they signed up through
        try:
            import share
            via = sub.get("via")
            terms = share.link_state(via)["follow"] if via else []
            ft, fh = follow_block(con, terms, 7 if weekly else 2, {i["id"] for i in items}, tl)
            extra_txt += ft
            extra_html += fh
        except Exception as ex:
            print(f"digest: follow block skipped: {ex}", file=sys.stderr)
    if weekly:
        br = con.execute("SELECT topics FROM briefings ORDER BY week DESC LIMIT 1").fetchone()
        for t in (json.loads(br["topics"]) if br else []):
            extra_txt += f"\n#{t['tag']}: {t['text']}\n"
            extra_html += (f'<p style="background:#fdf6e3;border-radius:8px;padding:10px 12px;color:#344054"><b>#{html.escape(t["tag"])} this week</b><br>'
                           f'{html.escape(t["text"])}</p>')
    if weekly:   # everyone's Sunday email: the Newsletter's on-the-air, software, FCC and Connecticut sections
        try:
            import newsletter
            nt, nh = newsletter.email_sections(newsletter.build())
            extra_txt += nt
            extra_html += nh
        except Exception as ex:
            print(f"digest: newsletter sections skipped: {ex}", file=sys.stderr)
    if weekly and sub is None and not web:   # owner's Sunday email only: what the scans found that still needs a look
        finds = con.execute("SELECT kind, name, url, blurb FROM discoveries WHERE status='new' AND ts>? ORDER BY score DESC, ts DESC LIMIT 5",
                            (int(time.time()) - 7 * 86400,)).fetchall()
        if finds:
            extra_txt += "\nNew finds to review:\n" + "\n".join(f"- {f['name']} ({f['kind']}): {f['blurb'][:100]}" for f in finds) + "\n"
            extra_html += ('<p style="background:#eef7ee;border-radius:8px;padding:10px 12px;color:#344054"><b>New finds to review</b><br>'
                           + "<br>".join(f'<a href="{html.escape(f["url"])}" style="color:#1a1d23">{html.escape(f["name"])}</a> '
                                         f'<span style="color:#667085;font-size:12px">{html.escape(f["kind"])} - {html.escape(f["blurb"][:100])}</span>' for f in finds)
                           + (f'<br><a href="{html.escape(cfg.get("public_url", ""))}#discover">Review them in the hub</a>' if cfg.get("public_url") else "") + "</p>")
    if weekly and sub is None and not web:   # owner's Sunday email: how the week of learning went (coach.py)
        try:
            import coach
            rc = coach.recap(con)["lines"]
            extra_txt += "\nYour week of learning:\n" + "\n".join("- " + l for l in rc) + "\n"
            extra_html += ('<p style="background:#eef2fb;border-radius:8px;padding:10px 12px;color:#344054"><b>Your week of learning</b><br>'
                           + "<br>".join(html.escape(l) for l in rc) + "</p>")
        except Exception as ex:
            print(f"digest: learning recap skipped: {ex}", file=sys.stderr)
    if weekly and sub is None and not web:   # owner's Sunday email: how the learning loops did (selfreport.py)
        try:
            import selfreport
            rl = selfreport.report(con)
            extra_txt += "\nHow your app did this week:\n" + "\n".join("- " + l for l in rl) + "\n"
            extra_html += ('<p style="background:#f3eefb;border-radius:8px;padding:10px 12px;color:#344054"><b>How your app did this week</b><br>'
                           + "<br>".join(html.escape(l) for l in rl) + "</p>")
        except Exception as ex:
            print(f"digest: self report skipped: {ex}", file=sys.stderr)
    if sub is None and not web and not weekly:   # owner's daily email: a minute of answer-key labels (same three stories as the Rate tab's first cards)
        try:
            rt, rh = rate_block(con, cfg.get("public_url", ""))
            extra_txt += rt
            extra_html += rh
        except Exception as ex:
            print(f"digest: rating prompt skipped: {ex}", file=sys.stderr)
    lesson = con.execute("SELECT term, text FROM lessons ORDER BY day DESC LIMIT 1").fetchone()
    if lesson and not weekly:
        extra_txt += f"\nOne thing to learn: {lesson['term']}\n{lesson['text']}\n"
        extra_html += (f'<p style="background:#fdf6e3;border-radius:8px;padding:10px 12px;color:#344054"><b>One thing to learn: '
                       f'{html.escape(lesson["term"])}</b><br>{html.escape(lesson["text"])}</p>')
    if mine:
        try:
            import dailyplus
            first_txt, first_html = dailyplus.live_on_air()
            rows = dailyplus.dx_rows(con)
            if rows:
                t, m = dailyplus.box("DX watch, last 24 hours", rows, "#eef7ee")
                first_txt, first_html = first_txt + t, first_html + m
            extra_txt, extra_html = first_txt + extra_txt, first_html + extra_html
        except Exception as ex:
            print(f"digest: today box skipped: {ex}", file=sys.stderr)
    msg = EmailMessage()
    msg["Subject"] = f"{head} · {today}"
    msg["From"] = f'HamAI <{GOES_CFG["sender"]}>'
    msg["To"] = sub["email"] if sub else ", ".join(cfg["recipients"])
    if unsub:
        msg["List-Unsubscribe"] = f"<{unsub}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="hamai.local")
    top_txt, top_html = "", ""
    if sub and link:   # subscribers get the way into the hub first: at the bottom of a long email it is easy to miss
        top_txt = f"Open the full hub: {link}\n"
        top_html = f'<p style="margin:0 0 16px"><a href="{html.escape(link)}" style="font-weight:600">Open the full hub</a></p>'
        link = ""
    msg.set_content((f"{head}, {today}\n" if web else "") + top_txt + f"{extra_txt}\n" + "\n".join(lines) + (f"\nFull hub: {link}\n" if link else "") + (f"\nView in browser: {viewlink}\n" if viewlink else "") + (f"\nUnsubscribe: {unsub}\n" if unsub else ""))
    note = "" if scored else '<p style="color:#667085;font-size:12px">(Ranking is by recency; add a Claude API key for scored summaries.)</p>'
    msg.add_alternative(
        f'<div style="font:15px/1.45 -apple-system,Segoe UI,sans-serif;max-width:620px;margin:auto">'
        + (f'<h2 style="margin:0 0 14px">{head} · {today}</h2>' if web else "") + f'{top_html}{extra_html}{"".join(body)}{note}'
        + (f'<p><a href="{html.escape(link)}">Open the full hub</a></p>' if link else "")
        + (f'<p style="color:#667085;font-size:12px">You subscribed to this. '
           + (f'<a href="{html.escape(viewlink)}">View in browser</a> · ' if viewlink else "") + f'<a href="{html.escape(unsub)}">Unsubscribe</a></p>' if unsub else "") + "</div>", subtype="html")
    return msg


def send(msg):
    pw = (MAIL_DIR / "mail-password.txt").read_text().strip()
    with smtplib.SMTP(GOES_CFG["smtp_host"], GOES_CFG["smtp_port"], timeout=30) as s:
        s.starttls(context=ssl.create_default_context())
        s.login(GOES_CFG["username"], pw)
        s.send_message(msg)


def in_window(cfg, weekly=False):
    now = dt.datetime.now(LOCAL)
    h, m = map(int, cfg.get("send_time", "07:30").split(":"))
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if weekly:
        if not cfg.get("weekly") or now.strftime("%a") != cfg.get("weekly_day", "Sun"):
            return False
        start += dt.timedelta(minutes=30)
    return start <= now < start + dt.timedelta(hours=3)


SUBS_SENT = db.ROOT / ".digest-subs-sent.json"


def store_web_copy(cfg, weekly):
    """Keep one generic HTML copy of today's digest for the 'View in browser' link (same for every subscriber)."""
    con = db.connect()
    day, kind = dt.datetime.now(LOCAL).date().isoformat(), "weekly" if weekly else "daily"
    row = con.execute("SELECT id FROM digests WHERE day=? AND kind=?", (day, kind)).fetchone()
    if row:
        return row["id"]
    msg = build(cfg, weekly, web=True)
    body = msg.get_body(("html",)).get_content()
    cur = con.execute("INSERT INTO digests(day,kind,subject,html,ts) VALUES(?,?,?,?,?)", (day, kind, msg["Subject"], body, int(time.time())))
    con.commit()
    return cur.lastrowid


PREVIEWS = []   # timestamps of recent previews (a click sends a real email, so it is rate limited)


def preview(cfg, link_id=None, weekly=False, send_it=True):
    """Build the subscriber email as it would look for someone who signed up through share link `link_id` (so it includes that link's followed
    topics) and mail it to the owner only, with [Preview] in the subject. Returns a small report."""
    import share
    global GOES_CFG
    if "GOES_CFG" not in globals():   # the cron entry point loads this in main(); the web app calls preview() directly
        GOES_CFG = tomllib.load(open(MAIL_DIR / "mail.conf", "rb"))
    now = time.time()
    PREVIEWS[:] = [t for t in PREVIEWS if now - t < 3600]
    if send_it and len(PREVIEWS) >= 5:
        raise PermissionError("That's 5 previews this hour. Try again later.")
    to = (cfg.get("recipients") or [None])[0]
    if not to:
        raise ValueError("No recipient is set for the digest in config.toml.")
    link = next((l for l in share.links() if l["id"] == link_id), None) if link_id else None
    sub = {"email": to, "via": link["id"] if link else None, "freq": "weekly" if weekly else "daily", "topics": []}
    msg = build(cfg, weekly, sub=sub)
    msg.replace_header("Subject", f"[Preview{' as ' + link['name'] if link else ''}] " + msg["Subject"])
    body = msg.get_body(("html", "plain")).get_content() if msg.is_multipart() else msg.get_content()
    report = {"to": to, "subject": msg["Subject"], "follows": len(share.link_state(link["id"])["follow"]) if link else 0,
              "has_follow_section": "On topics you follow" in body, "sent": False}
    if send_it:
        send(msg)
        PREVIEWS.append(now)
        report["sent"] = True
    return report


def send_subscribers(cfg, weekly):
    """Individually addressed copies (so each has its own unsubscribe link). Tracks who already got today's, so a
    failure part-way is retried by the next cron run inside the send window instead of repeating or skipping people."""
    import share
    todo = share.subscribers_for(weekly)
    if not todo or not share.base_url():
        return
    web_id = store_web_copy(cfg, weekly)
    state = json.loads(SUBS_SENT.read_text()) if SUBS_SENT.exists() else {}
    today, kind = dt.datetime.now(LOCAL).date().isoformat(), "weekly" if weekly else "daily"
    state = {k: v for k, v in state.items() if v == today}   # drop yesterday's entries
    todo = [s for s in todo if state.get(f"{kind}:{s['email']}") != today]
    for s in todo:
        try:
            send(build(cfg, weekly, sub=s, web_id=web_id))
        except Exception as ex:
            print(f"subscriber send failed ({s['email']}): {ex}")
            break   # likely an SMTP problem; retry next run
        state[f"{kind}:{s['email']}"] = today
        SUBS_SENT.write_text(json.dumps(state))
        time.sleep(1)
    print(f"{kind} subscriber copies sent: {sum(1 for k in state if k.startswith(kind))}/{len(share.subscribers_for(weekly))}")


def due(cfg, weekly=False):
    now = dt.datetime.now(LOCAL)
    h, m = map(int, cfg.get("send_time", "07:30").split(":"))
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    state = STATE_WEEKLY if weekly else STATE
    if weekly:
        if not cfg.get("weekly") or now.strftime("%a") != cfg.get("weekly_day", "Sun"):
            return False
        start += dt.timedelta(minutes=30)
    if not (start <= now < start + dt.timedelta(hours=3)):
        return False
    return not (state.exists() and state.read_text().strip() == now.date().isoformat())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--if-due", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--weekly", action="store_true", help="build/send the weekly roundup instead of the daily digest")
    ap.add_argument("--out")
    a = ap.parse_args()
    cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    if not (MAIL_DIR / "mail.conf").exists() and not a.out:
        print("no mail.conf: the email digest is not set up (see README, 'Email digest'); skipping")
        sys.exit(0)
    GOES_CFG = tomllib.load(open(MAIL_DIR / "mail.conf", "rb")) if (MAIL_DIR / "mail.conf").exists() else {}
    jobs = [(False, due(cfg)), (True, due(cfg, weekly=True))] if a.if_due else [(a.weekly, True)]
    for weekly, go in jobs:
        if not go:
            continue
        msg = build(cfg, weekly)
        if a.out:
            open(a.out, "wb").write(bytes(msg))
            print("saved", a.out)
        else:
            send(msg)
            (STATE_WEEKLY if weekly else STATE).write_text(dt.datetime.now(LOCAL).date().isoformat())
            print("sent", "weekly" if weekly else "daily", "to", msg["To"])
    if a.if_due:   # subscribers: anywhere inside the window, even after the owner's copy went out
        for weekly in (False, True):
            if in_window(cfg, weekly):
                send_subscribers(cfg, weekly)
