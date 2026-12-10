"""The owner's longer daily email: a "Today on the air" box, more top stories, topic sections, a headline list and
yesterday's DX watch spots. digest.py uses it only for your own daily copy (not the Sunday email, not subscribers).

config.toml: owner_top_n (default 25) stories with summaries, more_headlines (default 25) one-line links.
"""
import html
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import region
LOCAL = ZoneInfo("America/New_York")
WINDOW_S = 26 * 3600
PER_SECTION, TOP_PER_SOURCE, MORE_PER_SOURCE, TOP_FIRST = 3, 2, 2, 10


def _words(i):
    return f"{i['title']} {' '.join(i['tags'])}".lower()


def _has(pattern):
    rx = re.compile(pattern, re.I)
    return lambda i: bool(rx.search(_words(i)))


LOCAL_HEADING = region.STATE_NAME or "Local"
SECTIONS = [   # (heading, test); a story goes in the first section that takes it
    ("DX and DXpeditions", lambda i: _has(r"\bdx\b|dxpedition|\biota\b")(i)),
    ("Parks and summits", _has(r"\bpota\b|\bsota\b|\bwwff\b|parks on the air|summits on the air")),
    ("Contests", _has(r"contest|sprint\b|qso party|field day")),
    ("FCC and rules", lambda i: i["category"] == "regulatory" or _has(r"\bfcc\b|part 97|\bofcom\b")(i)),
    ("Gear and software", lambda i: i["category"] in ("gear-release", "software")),
    (LOCAL_HEADING, lambda i: i["local"] or bool(region.LOCAL_WORDS) and _has("|".join(map(re.escape, region.LOCAL_WORDS)))(i)),
]


def layout(items, top_n=25, more_n=25):
    """items: best first. -> (top, [(heading, stories)], more). No story appears twice; one source cannot fill a list."""
    used = set()

    def take(pool, n, cap, per=None):
        out, per = [], {} if per is None else per
        for i in pool:
            if len(out) >= n:
                break
            if i["id"] in used or per.get(i["source"], 0) >= (1 if i.get("kind") == "code" else cap):
                continue
            per[i["source"]] = per.get(i["source"], 0) + 1
            used.add(i["id"])
            out.append(i)
        return out

    shown = {}   # per-source count across both passes over the top list
    top = take([i for i in items if not i["muted"]], max(1, min(top_n, TOP_FIRST)), TOP_PER_SOURCE, shown)
    sections = []
    for heading, test in SECTIONS:   # local feeds count in Connecticut even when muted elsewhere
        room = min(PER_SECTION, top_n - len(used))
        got = take([i for i in items if test(i) and (not i["muted"] or (heading == LOCAL_HEADING and i["local"]))], room, 1)
        if got:
            sections.append((heading, got))
    top += take([i for i in items if not i["muted"]], top_n - len(used), TOP_PER_SOURCE, shown)   # thin sections: fill from the top
    more = take([i for i in items if not i["muted"]], more_n, MORE_PER_SOURCE)
    return top, sections, more


def candidates(con, local_names, now=None):
    since = int(now or time.time()) - WINDOW_S
    muted = {r[0] for r in con.execute("SELECT name FROM sources WHERE tune='muted' OR retired=1")}
    follows = [t[0].lower() for t in con.execute("SELECT term FROM follows")]
    boosted = {r[0] for r in con.execute("SELECT name FROM sources WHERE tune='boost'")}
    out = []
    for r in con.execute("SELECT * FROM items WHERE published>=? AND importance>=2 AND (group_id IS NULL OR group_id=id)", (since,)):
        d = dict(r, tags=json.loads(r["tags"] or "[]"))
        d["muted"], d["local"] = r["source"] in muted, r["source"] in local_names
        d["following"] = any(t in _words(d) for t in follows)
        d["rank"] = r["importance"] + (r["boost"] or 0) + (r["fb"] or 0) + (1 if r["source"] in boosted else 0)
        out.append(d)
    out.sort(key=lambda d: (not d["following"], -d["rank"], -d["published"]))
    return out


def on_air(bands, onair, local, now):
    """What answered, as plain data; a missing part is simply left out."""
    out = {}
    nums = dict(bands.get("numbers") or [])
    sun = [(k, nums[v]) for k, v in (("Solar flux", "Solar flux (SFI)"), ("Sunspots", "Sunspots"), ("K index", "K index"), ("A index", "A index")) if v in nums]
    if sun:
        out["sun"] = sun
    if bands.get("hf"):
        out["hf"] = [(b["band"], b.get("day") or "-", b.get("night") or "-") for b in bands["hf"]]
    sc = bands.get("scales") or {}
    if sc.get("days"):
        out["now"] = sc["now"]
        out["noaa"] = [(datetime.strptime(d["date"], "%Y-%m-%d").strftime("%a %b %-d"), f"G{d['g']}",
                        f"{d['kp_max']:.1f}" if d.get("kp_max") is not None else "-", f"{d['r_minor']}%" if d.get("r_minor") else "-") for d in sc["days"]]
    live = sorted((d for d in onair.get("dxpeditions") or [] if d.get("live")), key=lambda d: d["end"])
    if live:
        out["dx"] = [(d["call"], d["where"], datetime.strptime(d["end"], "%Y-%m-%d").strftime("%b %-d")) for d in live[:10]]
        out["dx_more"] = max(0, len(live) - 10)
    soon, end = [], now + timedelta(hours=48)
    for c in onair.get("contests") or []:
        try:
            a, b = (datetime.strptime(c[k], "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc) for k in ("start", "end"))
        except (KeyError, ValueError):
            continue
        if a <= end and b >= now:
            soon.append((not c.get("major"), a, c["name"], c["when"]))
    if soon:   # the eight that matter most, then in time order
        out["contests"] = [(name, when, not minor) for minor, _, name, when in sorted(sorted(soon)[:8], key=lambda x: x[1])]
    today = now.astimezone(LOCAL).date()
    nets = []
    for n in local.get("nets") or []:
        at = datetime.fromisoformat(n["start"]).astimezone(LOCAL)
        if at.date() == today:
            nets.append((f"{at:%-I:%M %p}", n["name"]))
    if nets:
        out["nets"] = nets
    if local.get("alerts"):
        out["alerts"] = [str(a.get("event") or a.get("headline") or a) if isinstance(a, dict) else str(a) for a in local["alerts"][:4]]
    if local.get("level"):
        out["ares"] = local["level"]
    return out


COLOUR = {"Good": "#157f3b", "Fair": "#a15c00", "Poor": "#b42318"}
MUTE = "color:#667085;font-size:12px"


def _head(title):
    return f'<div style="margin:14px 0 4px;font-size:12px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:#175cd3">{html.escape(title)}</div>'


def _table(rows, header=None):
    """rows: lists of ready-made HTML cells."""
    cell = "padding:4px 10px 4px 0;border-top:1px solid #d5e6f5;text-align:left;vertical-align:top;font-size:13px"
    top = "<tr>" + "".join(f'<th style="padding:0 10px 2px 0;text-align:left;font-weight:600;{MUTE}">{h}</th>' for h in header) + "</tr>" if header else ""
    return ('<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse">' + top
            + "".join("<tr>" + "".join(f'<td style="{cell}">{c}</td>' for c in r) + "</tr>" for r in rows) + "</table>")


def render_on_air(d):
    """on_air() data -> (plain text, html), one item per line."""
    if not d:
        return "", ""
    e = html.escape
    txt, htm = ["TODAY ON THE AIR"], []
    def part(title, lines, markup):
        txt.extend(["", title] + ["  " + x for x in lines])
        htm.append(_head(title) + markup)
    if d.get("alerts"):
        part("Weather alerts", d["alerts"], "".join(f'<div style="color:#b42318;font-weight:600">{e(a)}</div>' for a in d["alerts"]))
    if d.get("sun") or d.get("hf"):
        sun, hf = d.get("sun", []), d.get("hf", [])
        mark = lambda v: f'<span style="color:{COLOUR.get(v, "#344054")};font-weight:600">{e(v)}</span>'
        part("Band conditions", ([", ".join(f"{k} {v}" for k, v in sun)] if sun else []) + [f"{b}: day {x}, night {y}" for b, x, y in hf],
             (f'<div style="font-size:13px;margin-bottom:6px">' + " &nbsp;·&nbsp; ".join(f"{e(k)} <b>{e(v)}</b>" for k, v in sun) + "</div>" if sun else "")
             + (_table([[e(b), mark(x), mark(y)] for b, x, y in hf], ["Band", "Day", "Night"]) if hf else ""))
    if d.get("noaa"):
        n = d["now"]
        now_line = f"Now: radio blackout R{n['R']}, radiation storm S{n['S']}, geomagnetic storm G{n['G']}"
        part("NOAA space weather", [now_line] + [f"{day}: storm {g}, max Kp {kp}, blackout chance {r}" for day, g, kp, r in d["noaa"]],
             f'<div style="font-size:13px;margin-bottom:6px">{e(now_line)}</div>' + _table([[e(c) for c in r] for r in d["noaa"]], ["Day (UTC)", "Storm", "Max Kp", "Blackout chance"]))
    if d.get("dx"):
        more = f"and {d['dx_more']} more" if d.get("dx_more") else ""
        part("DXpeditions on now", [f"{c} - {w} (to {u})" for c, w, u in d["dx"]] + ([more] if more else []),
             _table([[f"<b>{e(c)}</b>", e(w), f'<span style="{MUTE}">to {e(u)}</span>'] for c, w, u in d["dx"]]) + (f'<div style="{MUTE}">{more}</div>' if more else ""))
    if d.get("contests"):
        part("Contests in the next 48 hours", [f"{name} - {when}" for name, when, _ in d["contests"]],
             _table([[(f"<b>{e(name)}</b>" if major else e(name)) + f'<br><span style="{MUTE}">{e(when)}</span>'] for name, when, major in d["contests"]]))
    if d.get("nets"):
        part("Local nets today", [f"{t}  {name}" for t, name in d["nets"]], _table([[f"<b>{e(t)}</b>", e(name)] for t, name in d["nets"]]))
    if d.get("ares"):
        part("ARES status", [d["ares"]], f'<div style="font-size:13px">{e(d["ares"])}</div>')
    return ("\n" + "\n".join(txt) + "\n",
            '<div style="background:#eef6fd;border-radius:10px;padding:12px 14px;margin:0 0 16px;color:#344054">'
            '<div style="font-size:17px;font-weight:700;color:#1a1d23">Today on the air</div>' + "".join(htm) + "</div>")


def live_on_air():
    """(plain text, html) of the box, from whatever answers right now."""
    got = []
    for name in ("bands", "onair", "local"):
        try:
            got.append(__import__(name).get())
        except Exception as ex:
            print(f"digest: {name} skipped: {ex}", file=sys.stderr)
            got.append({})
    try:
        return render_on_air(on_air(*got, datetime.now(timezone.utc)))
    except Exception as ex:
        print(f"digest: today on the air skipped: {ex}", file=sys.stderr)
        return "", ""


def box(title, rows, colour):
    """rows: [(label, text)] -> (plain text, html)."""
    txt = f"\n{title}\n" + "".join(f"- {a}: {b}\n" for a, b in rows)
    htm = (f'<p style="background:{colour};border-radius:8px;padding:10px 12px;color:#344054"><b>{html.escape(title)}</b><br>'
           + "<br>".join(f"<b>{html.escape(a)}:</b> {html.escape(b)}" for a, b in rows) + "</p>")
    return txt, htm


def tail(sections, more, story):
    """The parts after the top stories. story(item) -> (text, html) as digest.py renders one."""
    lines, body = [], []
    h = '<h3 style="margin:22px 0 10px;border-bottom:1px solid #e4e7ec;padding-bottom:4px">{}</h3>'
    for heading, got in sections:
        lines.append(f"== {heading} ==\n")
        body.append(h.format(html.escape(heading)))
        for i in got:
            t, m = story(i)
            lines.append(t)
            body.append(m)
    if more:
        lines.append("== More headlines ==\n" + "".join(f"• {i['title']} ({i['source']})\n  {i['url']}\n" for i in more))
        body.append(h.format("More headlines") + "".join(
            f'<p style="margin:0 0 7px"><a href="{html.escape(i["url"])}" style="color:#1a1d23">{html.escape(i["title"])}</a> '
            f'<span style="color:#667085;font-size:12px">{html.escape(i["source"])}</span></p>' for i in more))
    return lines, body


def plan(con, cfg):
    import db
    feeds = json.load(open(db.ROOT / "sources.json"))
    local_names = {f["name"] for f in feeds.get("feeds", []) if f.get("local")}
    return layout(candidates(con, local_names), int(cfg.get("owner_top_n", 25)), int(cfg.get("more_headlines", 25)))


def dx_rows(con, now=None):
    import radioalerts
    return [(datetime.fromtimestamp(e["ts"], LOCAL).strftime("%a %-I:%M %p"), e["text"]) for e in radioalerts.history(con, now)][:15]
