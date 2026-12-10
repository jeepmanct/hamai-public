"""Public, read-only copy of the hub behind unguessable per-person links, plus email-digest subscriptions.

Listens on 127.0.0.1:8766 only; expose it with a Tailscale Funnel path (see the Sharing tab). Started from app.py.
  /hub/s/<token>/            the site (same index.html in "share mode"; read-only API subset below)
  /hub/c/<token>             confirm a subscription (POST button, so mail scanners can't auto-confirm)
  /hub/u/<token>             unsubscribe (also RFC 8058 one-click POST)
The Funnel may or may not strip the /hub prefix before proxying, so both forms are accepted.

Never exposed here: Admin, Sharing, Discover, Saved, Ask, Explain/overview generation, and every write
(save/follow/read/price edits). Items are scrubbed of the owner's saved/read/following state.
State files (all git-ignored, 0600): share-tokens.json, share-visits.json, subscribers.json, share-secret.txt.
"""
import base64
import gzip
import hashlib
import hmac
import html
import json
import re
import secrets
import smtplib
import ssl
import threading
import time
import tomllib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import db

ROOT = db.ROOT
SUGGEST_FILE = ROOT / "share-suggestions.jsonl"   # what viewers typed in the Suggest tab (git-ignored)
STATE_FILE = ROOT / "share-state.json"   # per-link saves / votes (a viewer's own; never touches the owner's items table)
LINKS_FILE, VISITS_FILE, SUBS_FILE, SECRET_FILE = (ROOT / n for n in (
    "share-tokens.json", "share-visits.json", "subscribers.json", "share-secret.txt"))
PORT = 8766
MAX_SUBS = 100
PUBLIC_API = {"trends", "timeline", "field", "audio", "policy", "gear", "start", "today", "thread", "status", "items", "stats", "glossary", "lesson", "topic", "follows", "briefing", "whatsnew", "sources", "bands", "spots", "onair", "local", "research", "iono", "predictions", "software", "dxpaths", "newsletter", "similar"}
TABS_OK = {"sources", "saved", "rate", "suggest", "whatsnew", "today", "start", "policy", "gear", "field", "timeline", "trends", "weekly", "news", "top", "ask", "gloss", "charts", "weekly", "subscribe", "bands", "onair", "local", "research", "predictions", "topic", "software", "newsletter"}
STATIC_OK = {"vendor/chart.umd.min.js": "text/javascript", "fonts/inter-var.woff2": "font/woff2", "icon-192.png": "image/png", "icon-512.png": "image/png", "offline.html": "text/html; charset=utf-8"}
for _f in (ROOT / "static" / "splash").glob("*.png"):   # iOS launch images
    STATIC_OK["splash/" + _f.name] = "image/png"
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-']{1,64}@[A-Za-z0-9.\-]{1,190}\.[A-Za-z]{2,24}$")
_lock = threading.Lock()
_handlers = {}
_hits = {}   # (kind, ip) -> [timestamps]


# ---------- small state files ----------
def _read(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    tmp.chmod(0o600)
    tmp.replace(path)


def secret():
    if not SECRET_FILE.exists():
        SECRET_FILE.write_text(secrets.token_hex(32))
        SECRET_FILE.chmod(0o600)
    return SECRET_FILE.read_text().strip().encode()


def cfg():
    return tomllib.load(open(ROOT / "config.toml", "rb"))


def base_url():
    return str(cfg().get("share_url", "")).rstrip("/")


def limited(kind, ip, n, per):
    """True when `ip` already made n `kind` requests in the last `per` seconds (and records this one otherwise)."""
    now = time.time()
    with _lock:
        hits = [t for t in _hits.get((kind, ip), []) if t > now - per]
        if len(hits) >= n:
            _hits[(kind, ip)] = hits
            return True
        hits.append(now)
        _hits[(kind, ip)] = hits
        if len(_hits) > 5000:   # keep memory bounded
            _hits.clear()
        return False


# ---------- links ----------
def links():
    return _read(LINKS_FILE, {"links": []}).get("links", [])


def find_link(token):
    for l in links():
        if hmac.compare_digest(l["token"], token):
            return l
    return None


TAB_NAMES = ["today", "start", "news", "top", "saved", "rate", "suggest", "whatsnew", "sources", "weekly", "policy", "gear", "field", "timeline", "trends", "ask", "gloss", "charts", "subscribe", "bands", "onair", "local", "research", "predictions", "software", "newsletter"]
API_TABS = {"items": {"news", "top", "topic", "saved"}, "stats": {"charts", "news"}, "glossary": {"gloss"}, "lesson": {"news"}, "thread": {"news", "top", "today"}, "topic": {"news", "top", "topic"}, "today": {"today"}, "start": {"start"}, "policy": {"policy"}, "gear": {"gear"}, "field": {"field", "timeline"}, "timeline": {"timeline"}, "trends": {"trends"}, "audio": {"weekly"}, "briefing": {"weekly"}, "follows": None, "status": None, "whatsnew": {"whatsnew"}, "sources": {"sources"}, "bands": {"bands"}, "spots": {"bands"}, "iono": {"bands"}, "onair": {"onair"}, "local": {"local"}, "research": {"research"}, "predictions": {"predictions"}, "software": {"software", "newsletter"}, "dxpaths": {"onair", "newsletter"}, "newsletter": {"newsletter"}, "similar": {"news", "top", "today"}}   # None = always allowed


def link_allows(link, api):
    tabs = set(link.get("tabs") or [])
    need = API_TABS.get(api)
    return not tabs or need is None or bool(tabs & (need | {"topic"} if "news" in need else need))


def add_link(name, note="", expires_days=0, tabs=None, welcome="", notify_open=True):
    name = re.sub(r"\s+", " ", str(name)).strip()[:60]
    if not name:
        raise ValueError("Give the link a name (who it is for).")
    ls = links()
    if len(ls) >= 50:
        raise ValueError("50 links is the limit; revoke some first.")
    tabs = [t for t in (tabs or []) if t in TAB_NAMES]
    days = max(0, min(365, int(expires_days or 0)))
    ls.append({"id": secrets.token_hex(4), "name": name, "note": str(note).strip()[:120],
               "token": secrets.token_urlsafe(16), "created": int(time.time()),
               "expires": int(time.time()) + days * 86400 if days else 0,
               "tabs": [] if len(tabs) in (0, len(TAB_NAMES)) else tabs,
               "welcome": re.sub(r"\s+", " ", str(welcome or "")).strip()[:300], "notify": bool(notify_open)})
    _write(LINKS_FILE, {"links": ls})


def set_handbook(lid, on):
    """Open (or close) your ARRL Handbook to one link: its Handbook tab, page viewer, Handbook answers in Ask and story links.
    Off for every link unless you turn it on; the original PDF files are never served to a link."""
    ls = links()
    for l in ls:
        if l["id"] == lid:
            l["handbook"] = bool(on)
            _write(LINKS_FILE, {"links": ls})
            return
    raise ValueError("no such link")


HANDBOOK_API = ("api/handbook", "api/handbook/page", "api/handbook/img", "api/handbook/links", "api/handbook/daily")


def handbook_get(h, link, q, ip):
    """The Handbook routes for a link with the Handbook turned on: search/browse, page text, page images, term links. No PDF downloads."""
    import handbook
    rest = urlparse(h.path).path.split("/api/", 1)[1]
    try:
        if rest == "handbook/img":
            png = handbook.page_image(q.get("doc", ["0"])[0], q.get("page", ["1"])[0], q.get("w", ["1200"])[0])
            log_access(link["id"], ip, "api/handbook/img", 200)
            return h.send(200, png, "image/png")
        if rest == "handbook/page":
            data = handbook.page(q.get("doc", ["0"])[0], q.get("page", ["1"])[0])
        elif rest == "handbook/daily":
            i = q.get("i", [""])[0]
            data = handbook.section_at(int(i) if re.fullmatch(r"-?\d{1,6}", i or "") else None)
        elif rest == "handbook/links":
            data = _handlers["_handbook_links"]()
        else:
            qq = q.get("q", [""])[0].strip()[:200]
            data = {"available": handbook.available(), "stats": handbook.stats(), "q": qq, "shared": True,
                    **({"results": handbook.search(qq, 40)} if qq else {"browse": handbook.browse()})} if handbook.available() else {"available": False}
    except ValueError:
        return h.send(404, b"not found", "text/plain")
    except Exception:
        return h.send(500, b'{"error":"server error"}', "application/json")
    log_access(link["id"], ip, "api/" + rest, 200)
    return h.send(200, json.dumps(data).encode(), "application/json")


def rotate_link(lid):
    ls = links()
    for l in ls:
        if l["id"] == lid:
            l["token"] = secrets.token_urlsafe(16)
            _write(LINKS_FILE, {"links": ls})
            return
    raise ValueError("no such link")


def extend_link(lid, days):
    """Push an expiring link's end date out by `days` (from its current end, or from now if it already ended)."""
    days = max(1, min(365, int(days or 30)))
    ls = links()
    for l in ls:
        if l["id"] == lid:
            if not l.get("expires"):
                raise ValueError("That link never expires.")
            l["expires"] = max(int(l["expires"]), int(time.time())) + days * 86400
            _write(LINKS_FILE, {"links": ls})
            return l["expires"]
    raise ValueError("no such link")


def revoke_link(lid):
    ls = [l for l in links() if l["id"] != lid]
    _write(LINKS_FILE, {"links": ls})
    with _lock:
        st = _read(STATE_FILE, {})
        if st.pop(lid, None) is not None:
            _write(STATE_FILE, st)


def visit(lid):
    with _lock:
        v = _read(VISITS_FILE, {})
        d = v.setdefault(lid, {"total": 0, "last": 0, "days": {}})
        day = time.strftime("%Y-%m-%d")
        before = d["total"]
        d["total"] += 1
        d["last"] = int(time.time())
        d["days"][day] = d["days"].get(day, 0) + 1
        for k in sorted(d["days"])[:-90]:
            del d["days"][k]
        _write(VISITS_FILE, v)
    return before


ACCESS_FILE = ROOT / "share-access.jsonl"
_writes = [0]


def log_access(link_id, ip, what, code):
    """One line per request on a share link (or a failed token): when, which link, from where, what, result."""
    try:
        with _lock:
            with open(ACCESS_FILE, "a") as f:
                f.write(json.dumps({"ts": int(time.time()), "link": link_id, "ip": ip, "what": what[:60], "code": code}) + "\n")
            ACCESS_FILE.chmod(0o600)
            _writes[0] += 1
            if _writes[0] % 300 == 0:   # keep 14 days / 6000 lines
                cut = time.time() - 14 * 86400
                lines = [l for l in ACCESS_FILE.read_text().splitlines() if json.loads(l)["ts"] > cut][-6000:]
                ACCESS_FILE.write_text("\n".join(lines) + "\n")
    except Exception:
        pass


def access_summary(n=40):
    try:
        rows = [json.loads(l) for l in ACCESS_FILE.read_text().splitlines()[-4000:]]
    except (OSError, ValueError):
        return {"recent": [], "failed_24h": 0, "failed_ips": []}
    names = {l["id"]: l["name"] for l in links()}
    day = time.time() - 86400
    bad = [r for r in rows if r["link"] == "bad" and r["ts"] > day]
    ips = {}
    for r in bad:
        ips[r["ip"]] = ips.get(r["ip"], 0) + 1
    recent = [{**r, "name": names.get(r["link"], "(removed link)" if r["link"] != "bad" else "bad token")}
              for r in rows if r["what"] not in ("hit",)][-n:][::-1]
    return {"recent": recent, "failed_24h": len(bad), "failed_ips": sorted(ips.items(), key=lambda kv: -kv[1])[:3]}


def bump(lid, field, key):
    """Count one event (tab view or Ask question) for a link, bucketed by day for asks."""
    with _lock:
        v = _read(VISITS_FILE, {})
        d = v.setdefault(lid, {"total": 0, "last": 0, "days": {}})
        if field == "tabs":
            d.setdefault("tabs", {})[key] = d.get("tabs", {}).get(key, 0) + 1
        else:   # "asks" or "explains": per-day counters
            d.setdefault(field, {})[key] = d.get(field, {}).get(key, 0) + 1
            for k in sorted(d[field])[:-30]:
                del d[field][k]
        _write(VISITS_FILE, v)


def asks_today(lid):
    return _read(VISITS_FILE, {}).get(lid, {}).get("asks", {}).get(time.strftime("%Y-%m-%d"), 0)


def used_today(lid, field):
    return _read(VISITS_FILE, {}).get(lid, {}).get(field, {}).get(time.strftime("%Y-%m-%d"), 0)


def used_all_today(field):
    day = time.strftime("%Y-%m-%d")
    return sum(d.get(field, {}).get(day, 0) for d in _read(VISITS_FILE, {}).values())


def explains_today(lid):
    return used_today(lid, "explains")


def explains_all_today():
    return used_all_today("explains")


def asks_all_today():
    day = time.strftime("%Y-%m-%d")
    return sum(d.get("asks", {}).get(day, 0) for d in _read(VISITS_FILE, {}).values())


# ---------- a viewer's own saves and votes (per link, i.e. per person) ----------
STATE_MAX = 400   # saved stories, and separately voted stories, per link


FOLLOW_MAX = 30
FOLLOW_RE = re.compile(r"^[a-z0-9.+\- ]{1,24}$")   # same shape as the owner's follow terms


def link_state(lid):
    d = _read(STATE_FILE, {}).get(lid, {})
    return {"saved": set(d.get("saved", [])), "later": set(d.get("later", [])), "follow": list(d.get("follow", [])),
            "vote": {int(k): v for k, v in d.get("vote", {}).items()}}


def set_state(lid, what, item, value):
    """what = 'save' or 'later' (value bool), or 'vote' (value -1/0/1). Returns False when the link is already at its limit."""
    with _lock:
        st = _read(STATE_FILE, {})
        d = st.setdefault(lid, {"saved": [], "vote": {}})
        if what in ("save", "later"):
            key = "saved" if what == "save" else "later"
            ids = [i for i in d.get(key, []) if i != item]
            if value:
                if len(ids) >= STATE_MAX:
                    return False
                ids.append(item)
            d[key] = ids
        else:
            votes = d.setdefault("vote", {})
            if value:
                if str(item) not in votes and len(votes) >= STATE_MAX:
                    return False
                votes[str(item)] = value
            else:
                votes.pop(str(item), None)
        _write(STATE_FILE, st)
    return True


def set_follow(lid, term, on):
    """Returns the viewer's follow list, or None when adding would pass the limit."""
    with _lock:
        st = _read(STATE_FILE, {})
        d = st.setdefault(lid, {"saved": [], "vote": {}})
        terms = [t for t in d.get("follow", []) if t != term]
        if on:
            if len(terms) >= FOLLOW_MAX:
                return None
            terms.append(term)
        d["follow"] = terms
        _write(STATE_FILE, st)
        return terms


def follows_story(terms, story):
    text = ((story.get("title") or "") + " " + " ".join(story.get("tags") or [])).lower()
    return any(t in text for t in terms)


def overlay(o, state):
    """Put the viewer's own saved / vote marks on every story-shaped object (scrub() blanked the owner's)."""
    if isinstance(o, dict):
        if isinstance(o.get("id"), int) and "saved" in o:
            o["saved"] = 1 if o["id"] in state["saved"] else 0
            o["vote"] = state["vote"].get(o["id"], 0)
            if "later" in o:
                o["later"] = 1 if o["id"] in state["later"] else 0
            if "following" in o:
                o["following"] = follows_story(state["follow"], o)
        for v in o.values():
            overlay(v, state)
    elif isinstance(o, list):
        for x in o:
            overlay(x, state)
    return o


RATE_SCORES = (-1, 1, 2, 3, 4, 5)   # -1 = not about ham radio; "skip" is never stored


def rate_state(lid):
    return {int(k): v for k, v in _read(STATE_FILE, {}).get(lid, {}).get("rate", {}).items()}


def set_rating(lid, item, score):
    with _lock:
        st = _read(STATE_FILE, {})
        d = st.setdefault(lid, {"saved": [], "vote": {}})
        d.setdefault("rate", {})[str(item)] = score
        _write(STATE_FILE, st)


def rate_payload(lid):
    """The Rate stories tab for a viewer: the same fixed sample as the owner's, with the viewer's own scores and no scorer or owner scores."""
    mine = rate_state(lid)
    items = [{**i, "score": mine.get(i["id"])} for i in _handlers["_gold_items"]()]
    rated = [v for v in mine.values() if v >= 1]
    return {"items": items, "stats": {"total": len(items), "answered": sum(1 for i in items if i["score"] is not None), "rated": len(rated),
                                      "skipped": 0, "not_ai": sum(1 for v in mine.values() if v == -1)}}


def rating_lists():
    """{item_id: [viewer scores 1-5]} across all links (not-about-ham answers are left out)."""
    per = {}
    for d in _read(STATE_FILE, {}).values():
        for k, v in d.get("rate", {}).items():
            if v >= 1:
                per.setdefault(int(k), []).append(v)
    return per


def crowd(con):
    """For the owner: how the viewers' ratings compare with yours and the scorer's on the stories they rated (average of the viewers' scores)."""
    per = {}
    raters = set()
    for lid, d in _read(STATE_FILE, {}).items():
        for k, v in d.get("rate", {}).items():
            if v >= 1:
                per.setdefault(int(k), []).append(v)
                raters.add(lid)
    out = {"raters": len(raters), "ratings": sum(len(v) for v in per.values()), "stories": len(per)}
    try:
        out["pooled"] = con.execute("SELECT count(*) FROM gold WHERE src='viewers'").fetchone()[0]
    except Exception:
        out["pooled"] = 0
    if not per:
        return out
    try:
        rows = con.execute(f"SELECT item_id, score, haiku FROM gold WHERE item_id IN ({','.join('?' * len(per))})", list(per)).fetchall()
    except Exception:
        return out
    avg = {r["item_id"]: sum(per[r["item_id"]]) / len(per[r["item_id"]]) for r in rows}
    for name, col in (("vs_you", "score"), ("vs_scorer", "haiku")):
        pairs = [(avg[r["item_id"]], r[col]) for r in rows if r[col] is not None and r[col] >= 1]
        if len(pairs) >= 5:
            out[name] = {"n": len(pairs), "within1": round(100 * sum(abs(a - b) <= 1 for a, b in pairs) / len(pairs)),
                         "bias": round(sum(a - b for a, b in pairs) / len(pairs), 2)}   # + = viewers rate higher
    return out


TASTE_MIN = 6   # marks (thumbs + saves) a viewer needs before their Top view is re-ordered


def taste_adjust(con, items, state):
    """Re-order a viewer's Top list by their own thumbs and saves: tags / category / source they liked move up, ones they disliked move down
    (at most about one star either way). Only their own marks are used, never the owner's."""
    marks = {**{i: 1 for i in state["saved"]}, **{i: v for i, v in state["vote"].items() if v}}
    if len(marks) < TASTE_MIN or not items:
        return items
    ids = list(marks)[:800]
    aff = {}
    for r in con.execute(f"SELECT id, category, source, tags FROM items WHERE id IN ({','.join('?' * len(ids))})", ids):
        w = marks[r["id"]]
        keys = ["c:" + (r["category"] or ""), "s:" + (r["source"] or "")]
        try:
            keys += ["t:" + t for t in json.loads(r["tags"] or "[]")[:6]]
        except ValueError:
            pass
        for k in keys:
            aff[k] = aff.get(k, 0) + w
    if not aff:
        return items

    def adj(i):
        keys = ["c:" + (i.get("category") or ""), "s:" + (i.get("source") or "")] + ["t:" + t for t in (i.get("tags") or [])[:6]]
        raw = sum(aff.get(k, 0) for k in keys)
        return max(-1.0, min(1.0, raw / 4.0))   # a few agreeing marks reach the cap; one stray mark barely moves anything

    return sorted(items, key=lambda i: -((i.get("importance") or 0) + (i.get("boost") or 0) + adj(i)))


def liked_stories(con, n=8):
    """Stories viewers thumbed up or saved, most links first (for the owner's Sharing tab)."""
    count = {}
    for d in _read(STATE_FILE, {}).values():
        for i in set(d.get("saved", [])) | {int(k) for k, v in d.get("vote", {}).items() if v > 0}:
            count[i] = count.get(i, 0) + 1
    if not count:
        return []
    top = sorted(count.items(), key=lambda kv: -kv[1])[:n]
    rows = {r["id"]: r for r in con.execute(f"SELECT id, title, url FROM items WHERE id IN ({','.join('?' * len(top))})", [i for i, _ in top])}
    return [{"id": i, "title": rows[i]["title"], "url": rows[i]["url"], "n": c} for i, c in top if i in rows]


def idle_links(days=30):
    """Links that have not been opened for `days` (never-opened ones count from the day they were made). Returns [(id, name, idle_days)]."""
    now = time.time()
    seen = _read(VISITS_FILE, {})
    out = []
    for l in links():
        last = seen.get(l["id"], {}).get("last", 0)
        idle = (now - max(last, l.get("created", 0))) / 86400
        if idle >= days:
            out.append((l["id"], l["name"], int(idle)))
    return out


def revoke_idle(days=30):
    gone = idle_links(days)
    for lid, _, _ in gone:
        revoke_link(lid)
    return [n for _, n, _ in gone]


def vote_summary():
    out = {}
    for lid, d in _read(STATE_FILE, {}).items():
        v = d.get("vote", {}).values()
        out[lid] = {"up": sum(1 for x in v if x > 0), "down": sum(1 for x in v if x < 0), "saves": len(d.get("saved", [])), "rated": len(d.get("rate", {})), "follows": len(d.get("follow", []))}
    return out


def summary():
    v = _read(VISITS_FILE, {})
    week = time.strftime("%Y-%m-%d", time.localtime(time.time() - 6 * 86400))
    out = []
    mine = vote_summary()
    try:
        use = spend_estimate(db.connect())
    except Exception:
        use = {}
    for l in links():
        d = v.get(l["id"], {})
        tabs = sorted(d.get("tabs", {}).items(), key=lambda kv: -kv[1])[:3]
        idle = int((time.time() - max(d.get("last", 0), l.get("created", 0))) / 86400)
        out.append({**l, "idle_days": idle, "only": l.get("tabs") or [], "visits": d.get("total", 0), "last": d.get("last", 0), "tabs": tabs,
                    "asks": sum(d.get("asks", {}).values()),
                    "likes": mine.get(l["id"], {}),
                    "use": use.get("links", {}).get(l["id"], {}),
                    "week": sum(n for day, n in d.get("days", {}).items() if day >= week)})
    return out


# ---------- subscribers ----------
def subs():
    return _read(SUBS_FILE, {"subs": []}).get("subs", [])


def subscribers_for(freq_weekly):
    """Confirmed subscribers who should get this send (everyone gets the weekly; the daily only 'daily' ones)."""
    return [s for s in subs() if freq_weekly or s.get("freq") == "daily"]


def remove_sub(email):
    with _lock:
        _write(SUBS_FILE, {"subs": [s for s in subs() if s["email"] != email.lower()]})


def make_token(kind, **payload):
    body = base64.urlsafe_b64encode(json.dumps({"k": kind, **payload}, separators=(",", ":")).encode()).decode().rstrip("=")
    sig = hmac.new(secret(), body.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{body}.{sig}"


def read_token(token, kind):
    try:
        body, sig = token.rsplit(".", 1)
        if not hmac.compare_digest(sig, hmac.new(secret(), body.encode(), hashlib.sha256).hexdigest()[:32]):
            return None
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if data.get("k") != kind or data.get("exp", 1 << 60) < time.time():
            return None
        return data
    except Exception:
        return None


def redirect_sig(item_id):
    return hmac.new(secret(), f"r|{item_id}".encode(), hashlib.sha256).hexdigest()[:16]


def tracked_url(item_id):
    return f"{base_url()}/r/{item_id}.{redirect_sig(item_id)}"


def web_url(digest_id):
    sig = hmac.new(secret(), f"d|{digest_id}".encode(), hashlib.sha256).hexdigest()[:16]
    return f"{base_url()}/d/{digest_id}.{sig}"


def unsubscribe_url(email):
    return f"{base_url()}/u/{make_token('u', e=email)}"


def send_mail(msg):
    import digest
    c = tomllib.load(open(digest.MAIL_DIR / "mail.conf", "rb"))
    pw = (digest.MAIL_DIR / "mail-password.txt").read_text().strip()
    with smtplib.SMTP(c["smtp_host"], c["smtp_port"], timeout=30) as s:
        s.starttls(context=ssl.create_default_context())
        s.login(c["username"], pw)
        s.send_message(msg)
    return c["sender"]


CATEGORIES = {"gear-release", "digital-modes", "software", "technical", "dx-contests", "regulatory", "clubs-events", "emcomm", "homebrew", "how-to-opinion"}


def request_subscribe(email, freq, via, ip, topics=None):
    """Starts double opt-in. Always answers the same way so the form can't be used to probe who is subscribed."""
    email = str(email).strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 254:
        raise ValueError("That doesn't look like an email address.")
    freq = "weekly" if freq == "weekly" else "daily"
    if limited("sub-ip", ip, 4, 3600) or limited("sub-all", "x", 40, 86400) or limited("sub-mail", email, 1, 600):
        raise PermissionError("Too many requests - please try again later.")
    if len(subs()) >= MAX_SUBS or not base_url():
        raise PermissionError("Subscriptions are closed right now.")
    if any(s["email"] == email for s in subs()):
        return
    topics = sorted(t for t in (topics or []) if t in CATEGORIES)
    token = make_token("c", e=email, f=freq, via=via, topics=topics, exp=int(time.time()) + 48 * 3600)
    msg = EmailMessage()
    msg["Subject"] = "Confirm your HamAI subscription"
    msg["To"] = email
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="hamai.local")
    url = f"{base_url()}/c/{token}"
    msg.set_content(f"Someone (hopefully you) asked to get the HamAI {'daily digest and Sunday roundup' if freq == 'daily' else 'Sunday roundup'} "
                    f"at this address.\n\nConfirm: {url}\n\nThe link works for 48 hours. If this wasn't you, ignore this email and nothing happens.\n")
    sender = send_mail_with_from(msg)
    return sender


INVITES_PER_DAY = 30


def invite_subscribers(text, owner=""):
    """The owner adds people by address (comma, space or newline separated). Each gets ONE confirmation email saying who invited them
    and is added only when they confirm (same double opt-in as the public form, so nobody is mailed the newsletter unasked).
    -> {"sent": [...], "already": [...], "bad": [...]}"""
    found = [e.strip().lower().strip("<>,;") for e in re.split(r"[\s,;]+", str(text)) if e.strip()]
    if not found:
        raise ValueError("Type one or more email addresses.")
    if len(found) > 20:
        raise ValueError("Up to 20 addresses at a time.")
    if not base_url():
        raise PermissionError("Subscriptions need the share address (share_url in config.toml).")
    have = {s["email"] for s in subs()}
    rep = {"sent": [], "already": [], "bad": []}
    for email in dict.fromkeys(found):
        if not EMAIL_RE.match(email) or len(email) > 254:
            rep["bad"].append(email)
            continue
        if email in have:
            rep["already"].append(email)
            continue
        if len(have) + len(rep["sent"]) >= MAX_SUBS:
            raise PermissionError(f"The {MAX_SUBS}-subscriber limit is reached.")
        if limited("sub-invite", "owner", INVITES_PER_DAY, 86400) or limited("sub-mail", email, 1, 600):
            raise PermissionError("That's enough invitations for today; try again tomorrow.")
        token = make_token("c", e=email, f="weekly", via="owner", topics=[], exp=int(time.time()) + 7 * 86400)
        msg = EmailMessage()
        msg["Subject"] = f"{owner or 'Someone'} invited you to a weekly ham radio newsletter"
        msg["To"] = email
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain="hamai.local")
        msg.set_content(f"{owner or 'A fellow ham'} would like to send you a short weekly ham radio newsletter by email, every Sunday morning: the week's top stories, "
                        f"this weekend's contests and DXpeditions, new ham software, FCC deadlines and local ham news.\n\n"
                        f"To get it, confirm here: {base_url()}/c/{token}\n\nThe link works for 7 days. If you don't confirm, you won't hear from us again. "
                        f"Every newsletter has an unsubscribe link.\n")
        send_mail_with_from(msg)
        rep["sent"].append(email)
    return rep


def send_mail_with_from(msg):
    import digest
    c = tomllib.load(open(digest.MAIL_DIR / "mail.conf", "rb"))
    msg["From"] = f'HamAI <{c["sender"]}>'
    return send_mail(msg)


def confirm_subscribe(token):
    d = read_token(token, "c")
    if not d:
        raise ValueError("This confirmation link is invalid or has expired.")
    with _lock:
        cur = subs()
        if len(cur) >= MAX_SUBS and not any(s["email"] == d["e"] for s in cur):
            raise ValueError("Subscriptions are closed right now.")
        if not any(s["email"] == d["e"] for s in cur):
            cur.append({"email": d["e"], "freq": d.get("f", "daily"), "topics": d.get("topics", []), "via": d.get("via", ""), "ts": int(time.time())})
            _write(SUBS_FILE, {"subs": cur})
    return d["e"]


def unsubscribe(token):
    d = read_token(token, "u")
    if not d:
        raise ValueError("This unsubscribe link is invalid.")
    remove_sub(d["e"])
    return d["e"]


# ---------- pages ----------
PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>HamAI</title><style>
:root{color-scheme:light dark;--bg:#f6f7f9;--card:#fff;--fg:#1a1d23;--mut:#667085;--acc:#4f46e5}
@media(prefers-color-scheme:dark){:root{--bg:#0f1115;--card:#171a21;--fg:#e8eaf0;--mut:#9aa3b2;--acc:#8b93ff}}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,-apple-system,sans-serif;display:grid;place-items:center;min-height:100vh;padding:16px;box-sizing:border-box}
.c{background:var(--card);border-radius:14px;padding:24px;max-width:420px;width:100%;box-shadow:0 1px 4px #0002}
button{background:var(--acc);color:#fff;border:0;border-radius:10px;padding:12px 18px;font:inherit;cursor:pointer;min-height:44px}
p{color:var(--mut)}h1{font-size:19px;margin:0 0 8px}</style></head><body><div class="c">@@BODY@@</div></body></html>"""


def page(title, body, button=None):
    form = (f'<form method="post"><button>{html.escape(button)}</button></form>' if button else "")
    return PAGE.replace("@@BODY@@", f"<h1>{html.escape(title)}</h1><p>{body}</p>{form}").encode()


def scrub(o):
    """Remove the owner's personal state from API output."""
    if isinstance(o, dict):
        return {k: (0 if k in ("saved", "read", "later", "vote", "fb") else "" if k == "why" else False if k == "following" else scrub(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [scrub(x) for x in o]
    return o


PREVIEW_BOTS = re.compile(r"facebookexternalhit|facebot|twitterbot|slackbot|whatsapp|applebot|linkedinbot|discordbot|telegrambot|"
                          r"skypeuripreview|googlebot|bingpreview|signal|embedly|pinterest|redditbot|mastodon|iMessage|cfnetwork.*(linkpresentation)", re.I)


def og_tags(base, link):
    """Social-card tags so a link texted or posted somewhere unfurls as a titled card instead of a bare URL."""
    title = html.escape("HamAI - for " + link["name"])
    desc = html.escape(link.get("welcome") or "A curated, plain-English feed of amateur radio news, gear, DX and events.")
    img = html.escape(f"{base_url().rsplit('/hub', 1)[0]}{base}/icon-512.png")
    return (f'<meta property="og:type" content="website"><meta property="og:site_name" content="HamAI">'
            f'<meta property="og:title" content="{title}"><meta property="og:description" content="{desc}">'
            f'<meta property="og:image" content="{img}"><meta name="twitter:card" content="summary">'
            f'<meta name="description" content="{desc}">')


_STRIP_RE = re.compile(r"/\*@owner:(\w+):(async|sync)\*/.*?/\*@end\*/", re.S)


def strip_owner_js(h):
    """Share viewers do not need the owner-only tabs' code (about a quarter of the page script). static/index.html wraps those functions in
    /*@owner:NAME:async|sync*/ ... /*@end*/ markers; here each one is replaced with an empty function of the same name, so every call site keeps
    working but the bytes are not sent."""
    return _STRIP_RE.sub(lambda m: ("async " if m.group(2) == "async" else "") + f"function {m.group(1)}() {{}}", h)


_lazy_cache = {}


def lazy_owner(h):
    """The owner's own page: each *async* owner-only tab function becomes a small stub and the real code goes into one bundle (/owner-tabs.js) that loads
    in the background after the page is up (or at once when such a tab is opened first). Returns (page, bundle, version). Sync blocks stay inline because
    other code calls them directly. The stub awaits the bundle, then calls the global of the same name, which the bundle has just replaced."""
    got = _lazy_cache.get(hash(h))
    if got:
        return got
    parts = []

    def stub(m):
        if m.group(2) != "async":
            return m.group(0)
        parts.append(m.group(0))
        n = m.group(1)
        return f"async function {n}(...a) {{ await __ownerJS(); return {n}(...a); }}"
    page = _STRIP_RE.sub(stub, h)
    bundle = "/* owner-only tab code, loaded after the page */\n" + "\n".join(parts) + "\n"
    ver = hashlib.sha1(bundle.encode()).hexdigest()[:10]
    loader = ("<script>var __ownerP;function __ownerJS(){return __ownerP||(__ownerP=new Promise(function(ok,no){var s=document.createElement('script');"
              "s.src='/owner-tabs.js?v=" + ver + "';s.onload=function(){ok()};s.onerror=function(){__ownerP=null;no(new Error('Could not load the tab code - check your connection.'))};"
              "document.head.appendChild(s)}))}"
              "window.addEventListener('load',function(){setTimeout(function(){__ownerJS().catch(function(){})},1500)});</script>")
    page = page.replace("<head>", "<head>\n" + loader, 1)
    _lazy_cache.clear()
    _lazy_cache[hash(h)] = (page, bundle, ver)
    return _lazy_cache[hash(h)]


def share_page(base, link):
    tabs = json.dumps(link.get("tabs") or [])
    welcome = json.dumps(link.get("welcome") or "")
    h = strip_owner_js((ROOT / "static" / "index.html").read_text())
    boot = ("<script>window.__SHARE=true;window.__BASE=%s;window.__TABS=" + tabs + ";window.__WELCOME=" + welcome + ";window.__HB=" + ("true" if link.get("handbook") else "false") + ";(function(){var B=window.__BASE,F=window.fetch.bind(window);"
            "window.fetch=function(u,o){if(typeof u==='string'&&u.charAt(0)==='/'){var post=o&&o.method&&o.method!=='GET';"
            "if(post&&u!=='/subscribe'&&u!=='/api/ask'&&u!=='/api/hit'&&u!=='/api/explain'&&u!=='/api/vote'&&u!=='/api/suggest'&&u!=='/api/later'&&u!=='/api/follow'&&u!=='/api/gold'&&u!=='/api/save'&&u!=='/api/topic_overview')return Promise.resolve(new Response(JSON.stringify({error:'This is a read-only link.'}),{status:403}));"
            "u=B+u;}return F(u,o);};document.documentElement.classList.add('share');})();</script>"
            "<meta name=\"robots\" content=\"noindex,nofollow\">") % json.dumps(base)
    h = h.replace("<head>", "<head>\n" + og_tags(base, link) + boot, 1)
    for a in ('href="/manifest.webmanifest"', 'href="/icon-192.png"', 'src="/vendor/chart.umd.min.js"'):
        h = h.replace(a, a.replace('"/', f'"{base}/', 1))
    return h.encode()


# ---------- http ----------
class H(BaseHTTPRequestHandler):
    server_version = "hub"
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def ip(self):
        peer = self.client_address[0]
        if peer in ("127.0.0.1", "::1"):
            # the proxy in front (tailscale funnel) is the last hop to add an entry; anything before it was typed by the client, so a
            # visitor could otherwise invent a new "address" per request and walk around every per-address limit
            return (self.headers.get("X-Forwarded-For") or peer).split(",")[-1].strip()[:45]
        return peer

    def send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        if len(body) > 1400 and "gzip" in self.headers.get("Accept-Encoding", "") and \
                ctype.split(";")[0] in ("text/html", "application/json", "text/javascript", "application/rss+xml", "application/manifest+json"):
            body = gzip.compress(body, 5)
            extra = {**(extra or {}), "Content-Encoding": "gzip", "Vary": "Accept-Encoding"}
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def route(self):
        path = urlparse(self.path).path
        if path == "/hub" or path.startswith("/hub/"):
            path = path[4:] or "/"
        return path

    def authed(self, token):
        """Link for this token, or None. Repeated wrong tokens from one address get locked out for a while."""
        ip = self.ip()
        link = find_link(token)
        if link:
            if link.get("expires") and link["expires"] < time.time():
                return "expired"
            return link
        limited("bad", ip, 10 ** 9, 600)   # record the miss
        if len([t for t in _hits.get(("bad", ip), []) if t > time.time() - 600]) > 30:
            return "locked"
        return None

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = self.route()
        if path == "/healthz":
            return self.send(200, b"ok", "text/plain")
        m = re.match(r"^/d/(\d{1,9})\.([0-9a-f]{16})$", path)
        if m:
            sig = hmac.new(secret(), f"d|{m.group(1)}".encode(), hashlib.sha256).hexdigest()[:16]
            r = db.connect().execute("SELECT html, subject FROM digests WHERE id=?", (int(m.group(1)),)).fetchone()
            if not r or not hmac.compare_digest(sig, m.group(2)) or limited("web", self.ip(), 60, 60):
                return self.send(404, b"not found", "text/plain")
            doc = ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                   '<meta name="robots" content="noindex"><title>' + html.escape(r["subject"]) + '</title><body style="margin:0;padding:16px;'
                   'background:#fff;color:#1a1d23">' + r["html"] + "</body>")
            return self.send(200, doc.encode())
        m = re.match(r"^/r/(\d{1,9})\.([0-9a-f]{16})$", path)
        if m:
            return self.redirect(int(m.group(1)), m.group(2))
        m = re.match(r"^/s/([\w\-]{10,64})(/.*)?$", path)
        if m:
            return self.link_get(m.group(1), (m.group(2) or "/")[1:])
        m = re.match(r"^/([cu])/([\w\-=.]{10,600})$", path)
        if m:
            what = "Confirm your subscription" if m.group(1) == "c" else "Unsubscribe"
            ok = read_token(m.group(2), m.group(1))
            if not ok:
                return self.send(400, page("Link not valid", "This link is invalid or has expired."))
            who = html.escape(ok["e"])
            return self.send(200, page(what, f"{who}", "Confirm" if m.group(1) == "c" else "Unsubscribe"))
        self.send(404, b"not found", "text/plain")

    def redirect(self, item_id, sig):
        """Tracked link from a subscriber email: signed item id -> counted -> 302 to the story's own URL (from our DB)."""
        if not hmac.compare_digest(sig, redirect_sig(item_id)) or limited("redir", self.ip(), 120, 60):
            return self.send(404, b"not found", "text/plain")
        con = db.connect()
        r = con.execute("SELECT url FROM items WHERE id=?", (item_id,)).fetchone()
        if not r or not r["url"].startswith(("http://", "https://")):
            return self.send(404, b"not found", "text/plain")
        if not limited("click", f"{self.ip()}|{item_id}", 1, 86400):   # same address + story: count once a day
            try:
                _handlers["_click"](item_id)
            except Exception:
                pass
        return self.send(302, b"", "text/plain", {"Location": r["url"]})

    def link_get(self, token, rest):
        if limited("api", self.ip(), 240, 60):
            return self.send(429, b"slow down", "text/plain")
        link = self.authed(token)
        if link == "locked":
            log_access("bad", self.ip(), "locked", 429)
            return self.send(429, b"too many attempts", "text/plain")
        if link == "expired":
            log_access("bad", self.ip(), "expired link", 410)
            return self.send(410, page("This link has expired", "Ask whoever shared it for a new one."))
        if not link:
            log_access("bad", self.ip(), "wrong token", 404)
            return self.send(404, b"not found", "text/plain")
        base = f"/hub/s/{token}"
        if rest in ("", "index.html") and PREVIEW_BOTS.search(self.headers.get("User-Agent", "")):
            # link-preview crawlers (iMessage, Slack, WhatsApp...): serve only the card tags; don't count a visit or alert you
            log_access(link["id"], self.ip(), "preview card", 200)
            card = ('<!doctype html><meta charset="utf-8"><title>' + html.escape("HamAI - for " + link["name"]) + "</title>"
                    + og_tags(base, link) + "<body>HamAI</body>")
            return self.send(200, card.encode())
        if rest in ("", "index.html"):
            first = visit(link["id"]) == 0
            log_access(link["id"], self.ip(), "page", 200)
            if first and link.get("notify", True):
                try:
                    import tomllib
                    import watch
                    watch.notify(cfg(), f"open:{link['id']}", f"{link['name']} opened their link", "First visit to the link you shared.",
                                 db.connect(), tags=["eyes"])
                except Exception:
                    pass
            return self.send(200, share_page(base, link))
        if rest == "sw.js":
            return self.send(200, (ROOT / "static" / "sw.js").read_bytes(), "text/javascript", {"Service-Worker-Allowed": base + "/"})
        if rest == "feed.xml":
            if not link_allows(link, "items") or "_feed" not in _handlers:
                return self.send(404, b"not found", "text/plain")
            qs = parse_qs(urlparse(self.path).query)
            try:
                xml = _handlers["_feed"](qs.get("topic", [""])[0] or None, base_url())
            except Exception:
                return self.send(400, b"bad topic", "text/plain")
            log_access(link["id"], self.ip(), "feed " + (qs.get("topic", [""])[0] or "all")[:30], 200)
            return self.send(200, xml.encode(), "application/rss+xml; charset=utf-8")
        if rest == "manifest.webmanifest":
            man = json.dumps({"name": "HamAI", "short_name": "Signal Deck", "start_url": base + "/", "scope": base + "/",
                              "display": "standalone", "background_color": "#4f46e5", "theme_color": "#4f46e5",
                              "icons": [{"src": base + "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                                        {"src": base + "/icon-512.png", "sizes": "512x512", "type": "image/png"}]})
            return self.send(200, man.encode(), "application/manifest+json")
        if rest in STATIC_OK:
            return self.send(200, (ROOT / "static" / rest).read_bytes(), STATIC_OK[rest],
                             {"Cache-Control": "public, max-age=86400"})
        if rest == "api/visit":   # a viewer's own "new since you last visited" (they pass their last-visit time; nothing is stored here)
            if link.get("tabs") and not set(link["tabs"]) & STORY_TABS:
                return self.send(404, b"not found", "text/plain")
            try:
                last = int(parse_qs(urlparse(self.path).query).get("since", ["0"])[0])
            except (TypeError, ValueError):
                return self.send(400, b'{"error":"bad time"}', "application/json")
            now = int(time.time())
            if not now - 90 * 86400 <= last <= now:
                last = now - 86400
            try:
                data = _handlers["_visit"](last)
            except Exception:
                return self.send(500, b'{"error":"server error"}', "application/json")
            data["later"] = len(link_state(link["id"])["later"])
            return self.send(200, json.dumps(data).encode(), "application/json")
        if rest == "api/reader":
            return reader_get(self, link, parse_qs(urlparse(self.path).query), self.ip())
        if rest in HANDBOOK_API:
            if not link.get("handbook"):
                return self.send(404, b"not found", "text/plain")
            return handbook_get(self, link, parse_qs(urlparse(self.path).query), self.ip())
        if rest == "api/gold":   # the viewer's own copy of the Rate stories tab
            if link.get("tabs") and "rate" not in link["tabs"]:
                return self.send(404, b"not found", "text/plain")
            try:
                data = rate_payload(link["id"])
            except Exception:
                return self.send(500, b'{"error":"server error"}', "application/json")
            return self.send(200, json.dumps(data).encode(), "application/json")
        m = re.match(r"^api/(\w+)$", rest)
        if m and m.group(1) in PUBLIC_API and m.group(1) in _handlers and link_allows(link, m.group(1)):
            q = parse_qs(urlparse(self.path).query)
            st = link_state(link["id"])
            try:
                if m.group(1) == "follows":   # the viewer's own list (never the owner's)
                    data = sorted(st["follow"])
                elif m.group(1) == "items" and q.get("saved", [""])[0]:   # the viewer's own Saved list
                    data = _handlers["_items_ids"](sorted(st["saved"]))
                elif m.group(1) == "items" and q.get("later", [""])[0]:
                    data = _handlers["_items_ids"](sorted(st["later"]))
                elif m.group(1) == "items" and q.get("follow", [""])[0]:   # stories matching the topics this viewer follows
                    data = [i for i in _handlers["items"](q) if follows_story(st["follow"], i)] if st["follow"] else []
                else:
                    data = _handlers[m.group(1)](q)
                data = scrub(data)
                if m.group(1) == "items" and q.get("sort", [""])[0] == "top" and isinstance(data, list):
                    data = taste_adjust(db.connect(), data, st)
                data = overlay(data, st)
            except Exception:
                return self.send(500, b'{"error":"server error"}', "application/json")
            log_access(link["id"], self.ip(), "api/" + m.group(1), 200)
            return self.send(200, json.dumps(data).encode(), "application/json")
        self.send(404, b"not found", "text/plain")

    def do_POST(self):
        path = self.route()
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if 0 <= n <= 2048 else b""
        if n > 2048:
            return self.send(413, b"too large", "text/plain")
        m = re.match(r"^/([cu])/([\w\-=.]{10,600})$", path)
        if m:   # confirm / unsubscribe buttons and RFC 8058 one-click
            try:
                who = confirm_subscribe(m.group(2)) if m.group(1) == "c" else unsubscribe(m.group(2))
            except ValueError as ex:
                return self.send(400, page("Link not valid", html.escape(str(ex))))
            return self.send(200, page("Subscribed" if m.group(1) == "c" else "Unsubscribed",
                                       f"{html.escape(who)} " + ("will now get the digest. You can unsubscribe from any email." if m.group(1) == "c"
                                                                 else "will no longer get emails.")))
        m = re.match(r"^/s/([\w\-]{10,64})/api/(ask|hit|explain|topic_overview|vote|save|later|follow|gold|suggest)$", path)
        if m:
            return self.link_post(m.group(1), m.group(2), raw)
        m = re.match(r"^/s/([\w\-]{10,64})/subscribe$", path)
        if m:
            link = self.authed(m.group(1))
            if not link or link == "locked":
                return self.send(404, b"not found", "text/plain")
            if "application/json" not in self.headers.get("Content-Type", ""):
                return self.send(415, b'{"error":"json only"}', "application/json")
            try:
                body = json.loads(raw or b"{}")
                if body.get("website"):   # honeypot field real visitors never see
                    return self.send(200, b'{"ok":true}', "application/json")
                if not link_allows({"tabs": link.get("tabs")}, "follows") or (link.get("tabs") and "subscribe" not in link["tabs"]):
                    return self.send(403, b'{"error":"Subscriptions are not available on this link."}', "application/json")
                request_subscribe(body.get("email", ""), body.get("freq"), link["id"], self.ip(), body.get("topics"))
                return self.send(200, b'{"ok":true}', "application/json")
            except PermissionError as ex:
                return self.send(429, json.dumps({"error": str(ex)}).encode(), "application/json")
            except ValueError as ex:
                return self.send(400, json.dumps({"error": str(ex)}).encode(), "application/json")
            except Exception:
                return self.send(500, b'{"error":"Could not send the confirmation email. Try again later."}', "application/json")
        self.send(404, b"not found", "text/plain")


# ---------- owner controls, abuse view and spend estimate ----------
CONTROLS_FILE = ROOT / "share-controls.json"
_blocked = []   # (ts, ip, path) for every 429 sent to a visitor; in memory only (a restart clears it)


def controls():
    return _read(CONTROLS_FILE, {"ai_paused": False})


def set_ai_paused(on):
    with _lock:
        c = controls()
        c["ai_paused"] = bool(on)
        c["since"] = int(time.time()) if on else 0
        _write(CONTROLS_FILE, c)
    return c


def ai_paused():
    return bool(controls().get("ai_paused"))


def note_blocked(ip, path):
    _blocked.append((time.time(), ip, str(path)[:80]))
    del _blocked[:-2000]


def blocked_summary(hours=24):
    cut = time.time() - hours * 3600
    recent = [b for b in _blocked if b[0] >= cut]
    ips, paths = {}, {}
    for _, ip, path in recent:
        ips[ip] = ips.get(ip, 0) + 1
        k = re.sub(r"^/hub/s/[^/]+", "", path).split("?")[0]
        paths[k] = paths.get(k, 0) + 1
    top = lambda d: sorted(d.items(), key=lambda kv: -kv[1])[:3]
    return {"hours": hours, "count": len(recent), "ips": top(ips), "paths": top(paths)}


AVG_COST = {"asks": ("ask", 0.01), "explains": ("explain", 0.002), "overviews": ("topic", 0.003)}   # purpose in the usage table, fallback dollars each


def spend_estimate(con):
    """What each link's paid actions cost over the last 30 days. The usage table does not say which link asked, so this is the link's counts
    times the average cost of that kind of call (about right, never exact)."""
    avg = {}
    since = time.time() - 60 * 86400
    for key, (purpose, default) in AVG_COST.items():
        try:
            r = con.execute("SELECT count(*), COALESCE(sum(cost_usd),0) FROM usage WHERE purpose=? AND ts>=?", (purpose, since)).fetchone()
            avg[key] = (r[1] / r[0]) if r[0] >= 3 else default
        except Exception:
            avg[key] = default
    out, total = {}, 0.0
    for lid, d in _read(VISITS_FILE, {}).items():
        n = {k: sum(d.get(k, {}).values()) for k in ("asks", "explains", "overviews", "readers")}
        est = sum(n[k] * avg[k] for k in avg)
        out[lid] = {**n, "est": round(est, 3)}
        total += est
    return {"links": out, "total": round(total, 3)}


def _post_json(h, code, obj):
    if code == 429:
        try:
            note_blocked(h.ip(), h.path)
        except Exception:
            pass
    h.send(code, json.dumps(obj).encode(), "application/json")


def link_post(self, token, what, raw):
    link = self.authed(token)
    if not link or link == "locked":
        return self.send(404, b"not found", "text/plain")
    if "application/json" not in self.headers.get("Content-Type", ""):
        return _post_json(self, 415, {"error": "json only"})
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        return _post_json(self, 400, {"error": "bad json"})
    if not isinstance(body, dict):
        return _post_json(self, 400, {"error": "bad json"})
    ip = self.ip()
    log_access(link["id"], self.ip(), what, 200)
    if what == "hit":   # usage beacon: which tab, or which story was opened
        if limited("hit", ip, 120, 60):
            return _post_json(self, 429, {"error": "slow down"})
        tab = str(body.get("tab", ""))
        if tab in TABS_OK:
            bump(link["id"], "tabs", tab)
        if str(body.get("item", "")).isdigit() and not limited("click", f"{ip}|{body['item']}", 1, 86400):
            try:
                _handlers["_click"](int(body["item"]))
            except Exception:
                pass
        return _post_json(self, 200, {"ok": True})
    if what in ("vote", "save", "later"):
        return mark_post(self, link, what, body, ip)
    if what == "follow":
        return follow_post(self, link, body, ip)
    if what == "gold":
        return rate_post(self, link, body, ip)
    if what == "suggest":
        return suggest_post(self, link, body, ip)
    if what == "explain":
        return explain_post(self, link, body, ip)
    if what == "topic_overview":
        return overview_post(self, link, body, ip)
    if link.get("tabs") and "ask" not in link["tabs"]:
        return _post_json(self, 403, {"error": "Ask is not available on this link."})
    # Ask: paid, so capped per link per day, per address per hour, per day overall, and held back near the monthly budget
    if ai_paused():
        return _post_json(self, 429, {"error": "Ask is switched off for now."})
    c = cfg()
    per_link, per_day = int(c.get("share_ask_per_link_per_day", 5)), int(c.get("share_ask_per_day", 30))
    used = asks_today(link["id"])
    if used >= per_link:
        return _post_json(self, 429, {"error": f"This link's {per_link} questions for today are used up. Try again tomorrow."})
    if asks_all_today() >= per_day or limited("ask", ip, 10, 3600):
        return _post_json(self, 429, {"error": "Ask is busy right now. Please try again later."})
    budget = c.get("monthly_budget_usd")
    if budget:
        import llm
        spent = db.connect().execute("SELECT COALESCE(sum(cost_usd),0) FROM usage WHERE ts>=?", (llm.month_start(),)).fetchone()[0]
        if spent >= budget * 0.7:
            return _post_json(self, 429, {"error": "Ask is paused for the rest of the month."})
    q = str(body.get("q", "")).strip()[:300]
    if len(q) < 3:
        return _post_json(self, 400, {"error": "Type a question first."})
    bump(link["id"], "asks", time.strftime("%Y-%m-%d"))
    try:
        out = _handlers["_ask"](q, handbook=bool(link.get("handbook")))   # Handbook excerpts only for links you opened it to
    except PermissionError as ex:
        return _post_json(self, 429, {"error": str(ex)})
    except Exception:
        return _post_json(self, 500, {"error": "Something went wrong answering that."})
    out = scrub(out)
    out["remaining"] = max(0, per_link - used - 1)
    return _post_json(self, 200, out)


# ---------- suggestions from viewers ----------
SUGGEST_MAX_CHARS = 400


def suggestions(limit=30):
    out = []
    try:
        with open(SUGGEST_FILE) as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        return []
    return out[-limit:][::-1]


def suggest_add(link, text):
    rec = {"id": secrets.token_hex(4), "ts": int(time.time()), "link": link["id"], "name": link["name"], "text": text}
    with _lock:
        with open(SUGGEST_FILE, "a") as f:
            f.write(json.dumps(rec) + "\n")
        SUGGEST_FILE.chmod(0o600)
    return rec


def suggest_done(sid):
    with _lock:
        keep = [r for r in suggestions(10000)[::-1] if r["id"] != sid]
        with open(SUGGEST_FILE, "w") as f:
            for r in keep:
                f.write(json.dumps(r) + "\n")


def suggest_post(self, link, body, ip):
    """A viewer tells the owner about a missing source or anything else. Stored as plain text (never fetched or followed), capped per link,
    per address and per day, and pushed to the owner's phone."""
    if link.get("tabs") and "suggest" not in link["tabs"]:
        return _post_json(self, 403, {"error": "Suggestions are not available on this link."})
    text = re.sub(r"[\x00-\x08\x0b-\x1f]", "", str(body.get("text", ""))).strip()[:SUGGEST_MAX_CHARS]
    if len(text) < 5:
        return _post_json(self, 400, {"error": "Write a few words first."})
    if limited("suggest", ip, 5, 3600):
        return _post_json(self, 429, {"error": "Please wait a bit before sending another."})
    day = time.strftime("%Y-%m-%d")
    today = [r for r in suggestions(500) if time.strftime("%Y-%m-%d", time.localtime(r["ts"])) == day]
    per_link = int(cfg().get("share_suggest_per_link_per_day", 3))
    if sum(1 for r in today if r["link"] == link["id"]) >= per_link:
        return _post_json(self, 429, {"error": f"You've sent {per_link} today. Thank you! Try again tomorrow."})
    if len(today) >= int(cfg().get("share_suggest_per_day", 15)):
        return _post_json(self, 429, {"error": "Suggestions are busy right now. Please try again tomorrow."})
    if any(r["link"] == link["id"] and r["text"] == text for r in today):
        return _post_json(self, 200, {"ok": True})
    rec = suggest_add(link, text)
    try:
        import watch
        watch.notify(cfg(), f"sug:{rec['id']}", f"{link['name']} sent a suggestion", text[:160], db.connect(), tags=["bulb"])
    except Exception:
        pass
    return _post_json(self, 200, {"ok": True})


# ---------- reading mode for viewers ----------
def reader_get(self, link, q, ip):
    """The cleaned article for a story already in the hub (never a URL the viewer typed). A page that is already cached is free; fetching a
    new one is capped per link, per day overall and per address."""
    if link.get("tabs") and not set(link["tabs"]) & (STORY_TABS | {"topic", "saved"}):
        return self.send(404, b"not found", "text/plain")
    try:
        iid = int(q.get("id", ["0"])[0])
    except (TypeError, ValueError):
        return _post_json(self, 400, {"error": "bad id"})
    if limited("reader-any", ip, 60, 3600):
        return _post_json(self, 429, {"error": "Slow down a little."})
    con = db.connect()
    if con.execute("SELECT 1 FROM items WHERE id=?", (iid,)).fetchone() is None:
        return _post_json(self, 404, {"error": "no such story"})
    if con.execute("SELECT 1 FROM articles WHERE item_id=?", (iid,)).fetchone() is None:
        c = cfg()
        per_link, per_day = int(c.get("share_reader_per_link_per_day", 15)), int(c.get("share_reader_per_day", 60))
        if ai_paused() or used_today(link["id"], "readers") >= per_link or used_all_today("readers") >= per_day or limited("reader", ip, 10, 3600):
            return _post_json(self, 429, {"error": "Reading mode has reached its limit for now. Open the original instead."})
        bump(link["id"], "readers", time.strftime("%Y-%m-%d"))
    try:
        d = _handlers["_reader"](iid)
    except Exception:
        return _post_json(self, 500, {"error": "Could not open reading mode."})
    d["notes"] = []   # highlights and notes are the owner's
    return self.send(200, json.dumps(d).encode(), "application/json")


def paid_gate(self, link, ip, kind, label, per_link_default, per_day_default):
    """Caps for a shared-viewer action that costs an LLM call: per link per day, per day overall, per address per hour, and a pause near
    the monthly budget. Sends the refusal and returns True when the call must not go ahead; otherwise counts it and returns False."""
    if ai_paused():
        _post_json(self, 429, {"error": f"{label[0].upper() + label[1:]} are switched off for now."})
        return True
    c = cfg()
    per_link = int(c.get(f"share_{kind}_per_link_per_day", per_link_default))
    per_day = int(c.get(f"share_{kind}_per_day", per_day_default))
    used = used_today(link["id"], kind + "s")
    if used >= per_link:
        _post_json(self, 429, {"error": f"This link's {per_link} new {label} for today are used up. Try again tomorrow."})
        return True
    if used_all_today(kind + "s") >= per_day or limited(kind, ip, 10, 3600):
        _post_json(self, 429, {"error": f"{label[0].upper() + label[1:]} are busy right now. Please try again later."})
        return True
    budget = c.get("monthly_budget_usd")
    if budget:
        import llm
        spent = db.connect().execute("SELECT COALESCE(sum(cost_usd),0) FROM usage WHERE ts>=?", (llm.month_start(),)).fetchone()[0]
        if spent >= budget * 0.7:
            _post_json(self, 429, {"error": f"{label[0].upper() + label[1:]} are paused for the rest of the month."})
            return True
    bump(link["id"], kind + "s", time.strftime("%Y-%m-%d"))
    self._remaining = max(0, per_link - used - 1)
    return False


STORY_TABS = {"news", "top", "today"}   # story cards (and so Explain and topic pages) only exist on these tabs


def rate_post(self, link, body, ip):
    """One rating of a story in the answer-key sample. Kept per link; it is never written to the owner's gold table or the scorer's labels."""
    if link.get("tabs") and "rate" not in link["tabs"]:
        return _post_json(self, 403, {"error": "Rating is not available on this link."})
    if limited("rate", ip, 120, 60):
        return _post_json(self, 429, {"error": "Slow down a little."})
    try:
        item, score = int(body.get("id")), int(body.get("score"))
    except (TypeError, ValueError):
        return _post_json(self, 400, {"error": "bad request"})
    if score not in RATE_SCORES:
        return _post_json(self, 400, {"error": "score must be 1-5 or -1 (not about ham radio)"})
    if db.connect().execute("SELECT 1 FROM gold WHERE item_id=?", (item,)).fetchone() is None:
        return _post_json(self, 404, {"error": "not in the sample"})
    set_rating(link["id"], item, score)
    return _post_json(self, 200, rate_payload(link["id"])["stats"])


def follow_post(self, link, body, ip):
    """A viewer following a topic. Kept per link; the reply is their whole list (same shape as the owner's)."""
    if limited("follow", ip, 60, 60):
        return _post_json(self, 429, {"error": "Slow down a little."})
    term = str(body.get("term", "")).strip().lower()
    if not FOLLOW_RE.match(term):
        return _post_json(self, 400, {"error": "bad term"})
    terms = set_follow(link["id"], term, bool(body.get("on")))
    if terms is None:
        return _post_json(self, 429, {"error": f"You can follow up to {FOLLOW_MAX} topics on this link."})
    return _post_json(self, 200, sorted(terms))


def mark_post(self, link, what, body, ip):
    """A viewer's own thumbs-up/down and saves. Kept per link in share-state.json: they never reach the owner's items table, ranking or scorer."""
    if link.get("tabs") and not set(link["tabs"]) & (STORY_TABS | {"topic", "saved"}):
        return _post_json(self, 403, {"error": "Not available on this link."})
    if limited("mark", ip, 120, 60):
        return _post_json(self, 429, {"error": "Slow down a little."})
    try:
        item = int(body.get("id"))
        value = bool(body.get("saved")) if what == "save" else bool(body.get("on")) if what == "later" else int(body.get("vote", 0))
    except (TypeError, ValueError):
        return _post_json(self, 400, {"error": "bad request"})
    if what == "vote" and value not in (-1, 0, 1):
        return _post_json(self, 400, {"error": "bad vote"})
    if db.connect().execute("SELECT 1 FROM items WHERE id=?", (item,)).fetchone() is None:
        return _post_json(self, 404, {"error": "no such story"})
    if not set_state(link["id"], what, item, value):
        return _post_json(self, 429, {"error": f"You've reached the limit of {STATE_MAX} on this link."})
    return _post_json(self, 200, {"ok": True})


def explain_post(self, link, body, ip):
    """Explain a story for a shared viewer. A story that already has an explanation is served free; a new one costs an LLM call."""
    if link.get("tabs") and not set(link["tabs"]) & STORY_TABS:
        return _post_json(self, 403, {"error": "Explain is not available on this link."})
    try:
        item = int(body.get("id"))
    except (TypeError, ValueError):
        return _post_json(self, 400, {"error": "bad id"})
    if limited("explain-any", ip, 60, 3600):
        return _post_json(self, 429, {"error": "Slow down a little."})
    row = db.connect().execute("SELECT explain FROM items WHERE id=?", (item,)).fetchone()
    if row is None:
        return _post_json(self, 404, {"error": "no such story"})
    if row["explain"]:
        return _post_json(self, 200, {"explanation": row["explain"]})
    if paid_gate(self, link, ip, "explain", "explanations", 10, 60):
        return
    try:
        text = _handlers["_explain"](item)
    except PermissionError as ex:
        return _post_json(self, 429, {"error": str(ex)})
    except Exception:
        return _post_json(self, 500, {"error": "Could not explain that one."})
    return _post_json(self, 200, {"explanation": text, "remaining": self._remaining})


def overview_post(self, link, body, ip):
    """Write the short briefing for a topic page. Today's cached one is served free; a new one costs an LLM call and is then cached
    for everyone."""
    if link.get("tabs") and not set(link["tabs"]) & (STORY_TABS | {"topic"}):
        return _post_json(self, 403, {"error": "Topic overviews are not available on this link."})
    tag = str(body.get("tag", ""))
    if not re.match(r"^[a-z0-9.+\- ]{1,24}$", tag):
        return _post_json(self, 400, {"error": "bad tag"})
    if limited("overview-any", ip, 60, 3600):
        return _post_json(self, 429, {"error": "Slow down a little."})
    row = db.connect().execute("SELECT text FROM topics WHERE tag=? AND day=?", (tag, time.strftime("%Y-%m-%d"))).fetchone()
    if row and row[0]:
        return _post_json(self, 200, {"overview": row[0]})
    if paid_gate(self, link, ip, "overview", "topic overviews", 5, 30):
        return
    try:
        text = _handlers["_topic_overview"](tag)
    except PermissionError as ex:
        return _post_json(self, 429, {"error": str(ex)})
    except Exception:
        return _post_json(self, 500, {"error": "Could not write that overview."})
    return _post_json(self, 200, {"overview": text, "remaining": self._remaining})


H.link_post = link_post


def start(handlers):
    _handlers.update(handlers)
    class Server(ThreadingHTTPServer):
        request_queue_size = 64
        daemon_threads = True
    srv = Server(("127.0.0.1", PORT), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"share server on 127.0.0.1:{PORT}", flush=True)
