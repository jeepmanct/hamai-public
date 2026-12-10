"""What's on the air: contests this week (WA7BNM Contest Calendar) and DXpeditions (NG3K's Announced DX Operations).

Sources (both free RSS, no key):
  - https://www.contestcalendar.com/calendar.rss: the next ~8 days of contests; times like "1900Z-2300Z, Nov 14 (CW) and ...".
  - https://www.ng3k.com/adxo.xml: announced DX operations; titles like "Tanzania: Dec 23, 2026-Jan 6, 2027 -- 5H1RK -- QSL via: LoTW".
The app caches the result for 3 hours; a failed source just leaves its part empty.
"""
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import requests

import db
import region

UA = {"User-Agent": "hamai/0.1 (personal ham radio news reader)"}
CONTESTS = "https://www.contestcalendar.com/calendar.rss"
ADXO = "https://www.ng3k.com/adxo.xml"
MON = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
UTC = timezone.utc
HAMFESTS = "https://forums.qrz.com/index.php?forums/hamfest-swapmeet-convention-calendar.12/index.rss"
HOME_STATES = region.NEAR_STATES      # hamfests in these states are listed first ("near you")
HISTORY = db.ROOT / "hamhistory.json"


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%MZ")


def _date(mon, day, year, hhmm="0000"):
    """A UTC datetime; '2400Z' means midnight at the end of the day."""
    h, m = int(hhmm[:2]), int(hhmm[2:])
    return datetime(year, MON[mon[:3].lower()], int(day), tzinfo=UTC) + timedelta(hours=h, minutes=m)


def _year_for(mon, now):
    """The contest feed gives no year: pick the one that puts the date nearest to now (handles Dec -> Jan)."""
    y = now.year
    m = MON[mon[:3].lower()]
    if m - now.month > 6:
        return y - 1
    if now.month - m > 6:
        return y + 1
    return y


SEG_SPAN = re.compile(r"(\d{4})Z,\s*([A-Za-z]{3})\s+(\d{1,2})\s+to\s+(\d{4})Z,\s*([A-Za-z]{3})\s+(\d{1,2})")
SEG_DAY = re.compile(r"(\d{4})Z-(\d{4})Z,\s*([A-Za-z]{3})\s+(\d{1,2})")


def parse_contest_times(text, now):
    """'0000Z, Nov 14 to 2359Z, Nov 16 and 1900Z-2300Z, Nov 21 (Phone)' -> [(start, end, note)] as UTC datetimes."""
    out = []
    for seg in re.split(r"\s+and\s+", text or ""):
        note = (re.search(r"\(([^)]*)\)", seg) or [None, ""])[1]
        m = SEG_SPAN.search(seg)
        if m:
            a = _date(m[2], m[3], _year_for(m[2], now), m[1])
            b = _date(m[5], m[6], _year_for(m[5], now), m[4])
            out.append((a, b, note))
            continue
        m = SEG_DAY.search(seg)
        if m:
            y = _year_for(m[3], now)
            a, b = _date(m[3], m[4], y, m[1]), _date(m[3], m[4], y, m[2])
            if b <= a:
                b += timedelta(days=1)       # runs past midnight
            out.append((a, b, note))
    return out


MAJOR = re.compile(r"\b(CQ (WW|World ?Wide|WPX|160)|ARRL (DX|Sweepstakes|10.?Meter|160|RTTY Roundup|International|.*VHF|Field Day|School Club|Rookie)|"
                   r"IARU|NAQP|North American (QSO|Sprint)|Sweepstakes|Field Day|Stew Perry|WAE|All Asian|IOTA Contest|Straight Key Night|"
                   r"QSO Party|Worked All|Russian DX|OK/?OM DX|Helvetia|UBA DX|PACC|Jamboree on the Air|Winter Field Day)\b", re.I)
HOME_PARTY = re.compile(r"\b(" + "|".join(region.NEAR_STATE_NAMES + (["New England"] if region.STATE in "CT MA RI VT NH ME".split() and region.STATE else []) or ["(?!)"]) + r") QSO Party\b", re.I)


def tag(c):
    """Add 'major' (one of the big contests or a QSO party) and 'near' (a QSO party in or next to Connecticut)."""
    c["major"] = bool(MAJOR.search(c["name"]))
    c["near"] = bool(HOME_PARTY.search(c["name"]))
    return c


def weekend(contests, now=None):
    """Contests running at some point between Friday 00:00 and Monday 06:00 US Eastern of this weekend (the coming one, Monday to
    Thursday), big ones and nearby QSO parties first."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("America/New_York")
    loc = (now or datetime.now(UTC)).astimezone(tz)
    fri = (loc - timedelta(days=loc.weekday() - 4)).replace(hour=0, minute=0, second=0, microsecond=0)
    mon = fri + timedelta(days=3, hours=6)
    a, b = _iso(fri.astimezone(UTC)), _iso(mon.astimezone(UTC))
    out = [c for c in contests if c["start"] < b and c["end"] > a]
    return sorted(out, key=lambda c: (not c.get("near"), not c.get("major"), c["start"])), fri.strftime("%Y-%m-%d")


def parse_contests(xml_text, now):
    out = []
    for it in ET.fromstring(xml_text.strip()).iter("item"):
        segs = parse_contest_times(it.findtext("description"), now)
        if not segs:
            continue
        live = next((s for s in segs if s[0] <= now < s[1]), None)
        nxt = next((s for s in segs if s[0] > now), None)
        if not live and not nxt:
            continue                          # already over
        cur = live or nxt
        out.append(tag({"name": (it.findtext("title") or "").strip(), "url": (it.findtext("link") or "").strip(),
                        "when": " ".join((it.findtext("description") or "").split()),
                        "start": _iso(cur[0]), "end": _iso(cur[1]), "note": cur[2], "live": bool(live)}))
    out.sort(key=lambda c: (not c["live"], c["start"]))
    return out


DATES = re.compile(r"([A-Za-z]{3})\s+(\d{1,2})(?:,\s*(\d{4}))?\s*-\s*(?:([A-Za-z]{3})\s+)?(\d{1,2}),\s*(\d{4})")


def parse_dx_title(title):
    """'Falkland Is: Dec 12, 2026-Jan 2, 2027 -- VP8THW -- QSL via: LoTW' -> dict, or None if the dates do not parse."""
    parts = [p.strip() for p in (title or "").split(" -- ")]
    if len(parts) < 2 or ":" not in parts[0]:
        return None
    where, dates = parts[0].split(":", 1)
    m = DATES.search(dates)
    if not m:
        return None
    m1, d1, y1, m2, d2, y2 = m.groups()
    try:
        start = _date(m1, d1, int(y1 or y2))
        end = _date(m2 or m1, d2, int(y2))
    except (KeyError, ValueError):
        return None
    if end < start and not y1:                # "Dec 28-Jan 5, 2027" without a first year
        start = start.replace(year=start.year - 1)
    qsl = next((p.split(":", 1)[1].strip() for p in parts[2:] if p.lower().startswith("qsl")), "")
    return {"where": where.strip(), "call": parts[1], "start": start.strftime("%Y-%m-%d"), "end": end.strftime("%Y-%m-%d"),
            "dates": dates.strip(), "qsl": qsl}


def parse_dxpeditions(xml_text, now, ahead_days=60):
    out, seen = [], set()
    today, horizon = now.strftime("%Y-%m-%d"), (now + timedelta(days=ahead_days)).strftime("%Y-%m-%d")
    for it in ET.fromstring(xml_text.strip()).iter("item"):
        d = parse_dx_title(it.findtext("title"))
        if not d or d["end"] < today or d["start"] > horizon:
            continue
        info = re.search(r"Source:[^\n]*\n(.*)", it.findtext("description") or "", re.S)
        d["info"] = " ".join(info[1].split()) if info else ""
        d["url"] = (it.findtext("link") or "").strip()
        d["live"] = d["start"] <= today
        k = (d["call"], d["start"])
        if k not in seen:
            seen.add(k)
            out.append(d)
    out.sort(key=lambda d: (not d["live"], d["start"] if not d["live"] else d["end"]))
    return out


MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
FEST_DATE = re.compile(rf"\b({MONTHS})[a-z]*\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*(?:-|to|&|and)\s*(?:(?:{MONTHS})[a-z]*\.?\s+)?\d{{1,2}}(?:st|nd|rd|th)?)?,?\s*(\d{{4}})?", re.I)
FEST_DMY = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({MONTHS})[a-z]*\.?,?\s*(\d{{4}})?", re.I)         # "24 October 2026"
FEST_STATE = re.compile(r",\s*([A-Z]{2})\b")
NEAR_NAMES = re.compile(r"\b(" + "|".join(region.NEAR_STATE_NAMES or ["(?!)"]) + r")\b", re.I)


def parse_hamfests(xml_text, now):
    """QRZ forum calendar threads -> upcoming events. Dates and the state come from the title when it has them ('... March 12th-14th 2027-Visalia, CA')."""
    out = []
    for it in ET.fromstring(xml_text.strip()).iter("item"):
        title = " ".join((it.findtext("title") or "").split())
        if not title:
            continue
        start = ""
        m = FEST_DATE.search(title)
        if m:
            mon_s, day_s, year_s = m[1], m[2], m[3]
        else:
            m = FEST_DMY.search(title)
            mon_s, day_s, year_s = (m[2], m[1], m[3]) if m else (None, None, None)
        if mon_s:
            mon = MON[mon_s[:3].lower()]
            year = int(year_s) if year_s else _year_for(mon_s, now)
            try:
                dt = datetime(year, mon, int(day_s), tzinfo=UTC)
            except ValueError:
                dt = None
            if dt:
                if not year_s and dt < now - timedelta(days=1) and (now - dt).days > 150:
                    dt = dt.replace(year=year + 1)
                if dt < now - timedelta(days=1):
                    continue                       # already over
                start = dt.strftime("%Y-%m-%d")
        if not start:
            continue                               # no date in the title: cannot tell if it is still ahead
        st = FEST_STATE.search(title)
        state = st[1] if st else ""
        out.append({"title": title, "url": (it.findtext("link") or "").strip(), "start": start, "state": state,
                    "near": state in HOME_STATES or bool(NEAR_NAMES.search(title))})
    out.sort(key=lambda e: (not e["near"], e["start"]))
    return out[:40]


ARRL_CONV = "https://www.arrl.org/hamfests"
CONV_ROW = re.compile(rf"<p>\s*({MONTHS})[a-z]*\s+(\d{{1,2}})[^|<]*\|\s*<a href=\"([^\"]+)\">(.*?)</a>(.*?)</p>", re.I | re.S)


def parse_conventions(html_text, now):
    """ARRL's list of division conventions and other major conventions ('April 17 | <a href=..>Ham Radio University</a>, ARRL Hudson Division Convention, Brookville, New York')."""
    out = []
    for m in CONV_ROW.finditer(html_text):
        mon = MON[m[1][:3].lower()]
        try:
            dt = datetime(now.year, mon, int(m[2]), tzinfo=UTC)
        except ValueError:
            continue
        if dt < now - timedelta(days=1):
            dt = dt.replace(year=now.year + 1)
        clean = lambda x: " ".join(re.sub(r"<[^>]+>", "", x).replace("&amp;", "&").split()).strip(" ,")
        title = clean(m[4] + m[5])
        url = m[3] if m[3].startswith("http") else "https://www.arrl.org" + m[3]
        out.append({"title": title, "url": url, "start": dt.strftime("%Y-%m-%d"), "state": "",
                    "near": bool(NEAR_NAMES.search(title)), "src": "ARRL"})
    return out


def history(now):
    """Ham radio milestones on today's date; when there is none, the next few coming up."""
    try:
        items = json.loads(HISTORY.read_text())
    except (OSError, ValueError):
        return {"today": [], "next": []}
    def days(e):
        try:
            d = datetime(now.year, e["m"], e["d"], tzinfo=UTC)
        except ValueError:
            return 999
        return (d - now.replace(hour=0, minute=0, second=0, microsecond=0)).days % 366
    fmt = lambda e: {"date": f"{list(MON)[e['m'] - 1].title()} {e['d']}", "year": e["y"], "ago": now.year - e["y"], "text": e["t"]}
    today = [fmt(e) for e in items if days(e) == 0]
    nxt = [dict(fmt(e), in_days=days(e)) for e in sorted(items, key=days) if 0 < days(e) <= 45][:3]
    return {"today": today, "next": nxt}


def get(now=None):
    now = now or datetime.now(UTC)
    out = {"fetched": int(time.time()), "credit": "Contests: WA7BNM Contest Calendar. DXpeditions: NG3K ADXO. Hamfests: QRZ Forums calendar and ARRL.",
           "contests": [], "dxpeditions": [], "hamfests": [], "errors": []}
    out["history"] = history(now)
    for key, url, parse in (("contests", CONTESTS, parse_contests), ("dxpeditions", ADXO, parse_dxpeditions), ("hamfests", HAMFESTS, parse_hamfests),
                            ("conventions", ARRL_CONV, parse_conventions)):
        try:
            r = requests.get(url, headers=UA, timeout=20)
            r.raise_for_status()
            out[key] = parse(r.text, now)
        except Exception as ex:
            out["errors"].append(f"{key}: {type(ex).__name__}")
    conv = out.pop("conventions", [])
    words = lambda t: {w for w in re.findall(r"[a-z]{3,}", t.lower())} - {"arrl", "division", "convention", "hamfest", "ham", "radio", "amateur"}
    same = lambda c: any(e["start"] == c["start"] and len(words(e["title"]) & words(c["title"])) >= 1 for e in out["hamfests"])
    out["hamfests"] = sorted(out["hamfests"] + [c for c in conv if not same(c)], key=lambda e: (not e["near"], e["start"]))[:50]
    out["weekend"], out["weekend_of"] = weekend(out["contests"], now)
    return out


def weekend_push(now=None):
    """Friday morning: one push listing this weekend's big contests (and any nearby QSO party)."""
    import tomllib
    import watch
    d = get(now)
    if "contests" in " ".join(d["errors"]):
        print("onair: contest calendar unavailable, no weekend push")
        return None
    big = [c for c in d["weekend"] if c["major"] or c["near"]]
    if not big:
        print("onair: no major contests this weekend")
        return None
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("America/New_York")
    when = lambda c: datetime.fromisoformat(c["start"].replace("Z", "+00:00")).astimezone(tz).strftime("%a %-I:%M %p")
    msg = "; ".join(f"{c['name']} ({'on now' if c['live'] else when(c)})" for c in big[:6]) + (f"; and {len(d['weekend']) - len(big[:6])} smaller ones" if len(d["weekend"]) > len(big[:6]) else "")
    cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    watch.notify(cfg, "onair:weekend:" + d["weekend_of"], f"Contests this weekend: {len(big)} big one{'s' if len(big) != 1 else ''}", msg, db.connect(),
                 tags=["trophy"], kind="onair", click=(cfg.get("public_url") + "#onair") if cfg.get("public_url") else None)
    print("onair: pushed", msg)
    return msg


if __name__ == "__main__":
    import json
    import sys
    if "--weekend" in sys.argv:
        weekend_push()
    else:
        print(json.dumps(get(), indent=1)[:3000])
