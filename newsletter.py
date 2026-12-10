"""'This week in ham radio': the Newsletter page and the Newsletter sections of the Sunday email, from one place.

build() collects the week from what hamai already has (no Claude calls): top stories, the weekly briefing topics, this weekend's
big contests, DXpeditions with beam headings, new software releases, FCC dockets with deadlines or new activity, and
local news. Nothing of the owner's (ratings, saved stories, programs marked "I run this") is in it, so it is safe for
share links and subscribers.
email_sections() renders the parts the weekly digest does not already have (on the air, software, FCC, local news) as
(text, html) for digest.build().
"""
import html
import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import db
import region

TZ = ZoneInfo("America/New_York")


def top_stories(con, now, n=10):
    rows = con.execute(
        "SELECT id, title, url, source, published, summary, importance, category FROM items WHERE published >= ? AND importance >= 4 "
        "AND (group_id IS NULL OR group_id=id) AND kind != 'code' AND source NOT IN (SELECT name FROM sources WHERE tune='muted') "
        "ORDER BY importance + COALESCE(boost,0) + COALESCE(fb,0) DESC, published DESC LIMIT 40", (now - 7 * 86400,)).fetchall()
    seen, out = set(), []
    for r in rows:                                   # one story per source first, so the list is varied
        if r["source"] in seen and len(out) < 6:
            continue
        seen.add(r["source"])
        out.append(dict(r))
        if len(out) >= n:
            break
    return out


def build(onair_data=None, local_data=None, dxpaths=None, now=None):
    """The week as a dict. The getters let the web app pass its cached copies; the cron job fetches fresh ones."""
    import software
    now = int(now or time.time())
    con = db.connect()
    b = con.execute("SELECT topics FROM briefings ORDER BY week DESC LIMIT 1").fetchone()
    topics = [{"tag": t["tag"], "text": t["text"], "items": t["items"][:3]} for t in (json.loads(b["topics"]) if b else [])[:5]]
    sw = [p for p in software.catalog(con, days=8) if not p["latest"]["pre"] and p["latest"]["published"] >= now - 7 * 86400]
    sw.sort(key=lambda p: (-p["latest"]["importance"], -p["latest"]["published"]))
    rel = [{"program": p["program"], "version": p["latest"]["version"], "url": p["latest"]["url"], "published": p["latest"]["published"],
            "notes": software.notes(p["latest"]["notes"], 180)} for p in sw[:10]]
    o = {}
    try:
        if onair_data is None:
            import onair
            onair_data = onair.get()
        o = onair_data
    except Exception:
        pass
    contests = [c for c in o.get("weekend", []) if c.get("major") or c.get("near")][:8]
    soon = time.strftime("%Y-%m-%d", time.gmtime(now + 10 * 86400))
    dx = [dict(x) for x in o.get("dxpeditions", []) if x.get("live") or x["start"] <= soon][:10]
    try:
        import dxpath
        paths = (dxpaths or dxpath.get(o.get("dxpeditions", []), dxpath.home_qth()))["paths"]
        for x in dx:
            p = paths.get(dxpath.key(x)) or {}
            x["best"], x["bearing"] = p.get("best"), p.get("bearing")
    except Exception:
        pass
    fcc_d = []
    try:
        import fcc
        wk = time.strftime("%Y-%m-%d", time.gmtime(now - 7 * 86400))
        for d in fcc.api().get("dockets", []):
            new = [e for e in d.get("events", []) if e.get("day", "") >= wk]
            if d.get("next_deadline") or new:
                fcc_d.append({"name": d["name"], "title": d.get("title"), "url": d["url"], "deadline": d.get("next_deadline"),
                              "deadline_kind": d.get("deadline_kind"), "new": [{k: e.get(k) for k in ("day", "title", "who", "url")} for e in new[:3]]})
    except Exception:
        pass
    loc = {}
    try:
        if local_data is None:
            import local
            local_data = local.get()
        loc = {"level": local_data.get("level"), "posts": [p for p in local_data.get("posts", []) if p["published"] >= now - 7 * 86400][:6],
               "nets": len(local_data.get("nets", [])), "area": region.AREA, "owner": region.OWNER, "down": [r["call"] for r in local_data.get("repeaters", []) if r["state"] == "down"]}
    except Exception:
        pass
    return {"ts": now, "from": now - 7 * 86400, "to": now, "stories": top_stories(con, now), "topics": topics, "software": rel, "contests": contests,
            "weekend_of": o.get("weekend_of"), "dxpeditions": dx, "fcc": fcc_d, "local": loc}


def _local(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(TZ).strftime("%a %-I:%M %p")


def _day(d):
    return datetime.strptime(d, "%Y-%m-%d").strftime("%a %b %-d")


def email_sections(n):
    """(text, html) for the Sunday email: on the air this weekend, new software, FCC, local news. Times are US Eastern."""
    e = html.escape
    box = lambda title, rows: (f'<p style="background:#f2f4f7;border-radius:8px;padding:10px 12px;color:#344054"><b>{e(title)}</b><br>' + "<br>".join(rows) + "</p>") if rows else ""
    a = lambda url, t: f'<a href="{e(url)}" style="color:#1a1d23">{e(t)}</a>'
    txt, out = [], []
    rows_t, rows_h = [], []
    for c in n["contests"]:
        rows_t.append(f"- {c['name']}: {_local(c['start'])} to {_local(c['end'])} ET{' (near you)' if c.get('near') else ''} {c['url']}")
        rows_h.append(a(c["url"], c["name"]) + f' <span style="color:#667085;font-size:12px">{e(_local(c["start"]))} to {e(_local(c["end"]))} ET{" · near you" if c.get("near") else ""}</span>')
    for x in n["dxpeditions"]:
        extra = (f" · beam {x['bearing']}°" if x.get("bearing") is not None else "") + (f" · open up to {x['best']} when this was sent" if x.get("live") and x.get("best") else "") \
            + ("" if x.get("live") else f" · starts {_day(x['start'])}")
        rows_t.append(f"- DX: {x['call']} {x['where']} ({x['dates']}){extra} {x['url']}")
        rows_h.append(a(x["url"], x["call"]) + f' {e(x["where"])} <span style="color:#667085;font-size:12px">{e(x["dates"])}{e(extra)}</span>')
    if rows_t:
        txt.append("\nOn the air this weekend:\n" + "\n".join(rows_t))
        out.append(box("On the air this weekend", rows_h))
    if n["software"]:
        txt.append("\nNew software:\n" + "\n".join(f"- {r['program']} {r['version']}: {r['notes']} {r['url']}" for r in n["software"]))
        out.append(box("New software", [a(r["url"], f"{r['program']} {r['version']}") + (f' <span style="color:#667085;font-size:12px">{e(r["notes"])}</span>' if r["notes"] else "") for r in n["software"]]))
    if n["fcc"]:
        txt.append("\nFCC and rules:\n" + "\n".join(f"- Docket {f['name']} {f['title'] or ''}" + (f" ({f['deadline_kind'] or 'deadline'} {_day(f['deadline'])})" if f["deadline"] else "") + f" {f['url']}" for f in n["fcc"]))
        out.append(box("FCC and rules", [a(f["url"], "Docket " + f["name"]) + " " + e(f["title"] or "") + (f' <span style="color:#b42318">{e(f["deadline_kind"] or "Deadline")} {e(_day(f["deadline"]))}</span>' if f["deadline"] else "") for f in n["fcc"]]))
    L = n.get("local") or {}
    if L.get("level") or L.get("posts"):
        head = (f"ARES: {L['level']}" if L.get("level") else "") + (f" · reported down: {', '.join(L['down'])}" if L.get("down") else "")
        txt.append(f"\nAround {region.AREA}:\n" + (head + "\n" if head else "") + "\n".join(f"- {p['title']} ({p['source']}) {p['url']}" for p in L.get("posts", [])))
        out.append(box(f"Around {region.AREA}", ([e(head)] if head else []) + [a(p["url"], p["title"]) + f' <span style="color:#667085;font-size:12px">{e(p["source"])}</span>' for p in L.get("posts", [])]))
    return "\n".join(txt) + ("\n" if txt else ""), "".join(out)
