#!/usr/bin/env python3
"""Reading mode, highlights and notes (owner only; nothing here is reachable from share links).

Reading mode: `article(con, item_id)` fetches the story's own page through discover.safe_get (public hosts only, redirects re-checked,
size capped), pulls out the main text as a short list of typed blocks, and keeps a copy in the `articles` table so highlights stay
anchored to the same text. Links and images are dropped on purpose: it is a quiet reading view, "Open original" is one tap away.

Highlights/notes: rows in `notes`. A highlight is anchored by (block index, start, end) in UTF-16 units (what the browser reports) and
is checked against the stored block text, so a stale or forged anchor is refused. block = -1 is a note on the whole story.
"""
import json
import re
import time

import db

COLORS = ("yellow", "green", "blue", "pink")
MAX_PER_ITEM, MAX_TOTAL, MAX_NOTE, MAX_QUOTE = 100, 3000, 1000, 1500
SKIP_KINDS = ("video", "podcast")
STOP_H = re.compile(r"^(related|more (from|stories|on|news)|you (may|might) also|top stories|recommended|read next|trending|latest (news|stories)|sponsored|comments?\b|ai news without)", re.I)
NOISE = re.compile(r"^(when you purchase|if you buy|subscribe|sign up|share this|follow us|read more|advertisement|related (articles|posts)|cookie|we use cookies|"
                   r"click here|newsletter|join our|all rights reserved|©|copyright|skip to)", re.I)

# ---------- article extraction ----------


def _norm(s):
    return re.sub(r"\s+", " ", s or "").strip()


def _link_density(el):
    total = len(_norm(el.get_text(" ")))
    if not total:
        return 1.0
    return sum(len(_norm(a.get_text(" "))) for a in el.find_all("a")) / total


def extract(html_text):
    """Main article text from an HTML page -> {'blocks': [[kind, text], ...], 'words': n, 'author': str}. Kinds: h, p, li, q, pre."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html_text, "lxml")
    author = ""
    m = soup.find("meta", attrs={"name": "author"}) or soup.find("meta", attrs={"property": "article:author"})
    if m and m.get("content") and not m["content"].startswith("http"):
        author = _norm(m["content"])[:80]
    for t in soup(["script", "style", "noscript", "nav", "header", "footer", "aside", "form", "iframe", "svg", "button", "select", "template", "dialog"]):
        t.decompose()
    for t in soup.find_all(attrs={"class": re.compile(r"(^|[\s_-])(comment|comments|sidebar|share|social|promo|newsletter|related|cookie|advert|breadcrumb)([\s_-]|$)", re.I)}):
        t.decompose()

    def score(el):
        s = 0
        for p in el.find_all("p"):
            tx = _norm(p.get_text(" "))
            if len(tx) >= 40 and _link_density(p) < 0.5:
                s += len(tx)
        return s

    cands = soup.find_all(["article", "main"]) + soup.find_all(attrs={"role": "main"})
    best, best_s = None, 0
    for c in cands:
        s = score(c)
        if s > best_s:
            best, best_s = c, s
    if best_s < 600:            # no usable <article>/<main>: take the div/section holding most paragraph text, preferring the deepest near-tie
        scored = [(score(c), c) for c in soup.find_all(["div", "section"])]
        top = max((s for s, _ in scored), default=0)
        if top > best_s:
            near = [(len(c.get_text()), c) for s, c in scored if s >= top * 0.9]
            best, best_s = min(near, key=lambda x: x[0])[1], top
    if best is None:
        return {"blocks": [], "words": 0, "author": author}
    blocks, seen, chars = [], set(), 0
    for el in best.find_all(["h1", "h2", "h3", "h4", "p", "li", "blockquote", "pre"]):
        if el.name != "blockquote" and el.find(["p", "li", "blockquote", "pre", "h1", "h2", "h3", "h4"]) and el.name != "pre":
            continue                    # a wrapper: its children are taken instead
        if el.name == "blockquote" and el.find(["p", "li", "pre"]):
            continue
        tx = _norm(el.get_text(" ")) if el.name != "pre" else el.get_text().strip()[:1500]
        if not tx or tx in seen or NOISE.match(tx):
            continue
        if el.name in ("h1", "h2", "h3", "h4") and STOP_H.match(tx) and blocks:
            break                       # "Related stories", "Top Stories"...: everything after is page furniture
        kind = {"h1": "h", "h2": "h", "h3": "h", "h4": "h", "p": "p", "li": "li", "blockquote": "q", "pre": "pre"}[el.name]
        if el.name == "p" and el.find_parent("blockquote"):
            kind = "q"
        if kind in ("p", "q") and len(tx) < 25:
            continue
        if kind == "li" and (len(tx) < 12 or _link_density(el) > 0.6):
            continue
        if kind == "p" and _link_density(el) > 0.7 and len(tx) < 200:
            continue
        seen.add(tx)
        blocks.append([kind, tx[:4000]])
        chars += len(tx)
        if len(blocks) >= 400 or chars > 80000:
            break
    while blocks and blocks[-1][0] == "h":
        blocks.pop()                    # a heading with nothing under it
    words = sum(len(b[1].split()) for b in blocks if b[0] != "pre")
    return {"blocks": blocks, "words": words, "author": author}


def article(con, item_id, refresh=False):
    """Reader payload for one story (fetching and caching the page on first use)."""
    row = con.execute("SELECT id, title, url, source, published, kind, summary FROM items WHERE id=?", (int(item_id),)).fetchone()
    if not row:
        raise ValueError("no such story")
    base = {"id": row["id"], "title": row["title"], "url": row["url"], "source": row["source"], "published": row["published"], "summary": row["summary"] or ""}
    if row["kind"] in SKIP_KINDS:
        return {**base, "ok": False, "reason": "This is a " + row["kind"] + " - open it to listen or watch.", "blocks": [], "words": 0, "mins": 0}
    hit = con.execute("SELECT blocks, words, author FROM articles WHERE item_id=?", (row["id"],)).fetchone()
    if refresh and con.execute("SELECT 1 FROM notes WHERE item_id=? AND block>=0", (row["id"],)).fetchone():
        refresh = False                 # highlights are anchored to the stored text: never swap it out from under them
    if hit and not refresh:
        d = json.loads(hit["blocks"])
        return {**base, "ok": True, "blocks": d, "words": hit["words"], "author": hit["author"], "mins": max(1, round(hit["words"] / 230))}
    import discover
    try:
        page, _final = discover.safe_get(row["url"], limit=2_000_000)
        got = extract(page)
    except Exception as ex:
        return {**base, "ok": False, "reason": "Couldn't fetch the page (" + type(ex).__name__ + ").", "blocks": [], "words": 0, "mins": 0}
    if got["words"] < 120:
        return {**base, "ok": False, "reason": "Couldn't find readable text on that page (it may need JavaScript or a login).", "blocks": [], "words": got["words"], "mins": 0}
    con.execute("INSERT OR REPLACE INTO articles(item_id, ts, blocks, words, author) VALUES(?,?,?,?,?)",
                (row["id"], int(time.time()), json.dumps(got["blocks"]), got["words"], got["author"]))
    con.execute("DELETE FROM articles WHERE ts<? AND item_id NOT IN (SELECT item_id FROM notes) AND item_id NOT IN (SELECT id FROM items WHERE saved=1)",
                (int(time.time()) - 45 * 86400,))
    con.commit()
    return {**base, "ok": True, "blocks": got["blocks"], "words": got["words"], "author": got["author"], "mins": max(1, round(got["words"] / 230))}


# ---------- highlights and notes ----------


def _u16(text, s, e):
    b = text.encode("utf-16-le")
    return b[2 * s:2 * e].decode("utf-16-le", "ignore")


def _row(r):
    return {k: r[k] for k in r.keys()}


def for_item(con, item_id):
    return [_row(r) for r in con.execute("SELECT id, item_id, block, start, end, quote, color, note, ts FROM notes WHERE item_id=? ORDER BY block, start", (int(item_id),))]


def add(con, body):
    item_id = int(body["item_id"])
    if not con.execute("SELECT 1 FROM items WHERE id=?", (item_id,)).fetchone():
        raise ValueError("no such story")
    note = str(body.get("note", "")).strip()[:MAX_NOTE]
    block = int(body.get("block", -1))
    color = body.get("color") if body.get("color") in COLORS else "yellow"
    if con.execute("SELECT count(*) FROM notes").fetchone()[0] >= MAX_TOTAL:
        raise ValueError(f"{MAX_TOTAL} notes is the limit; delete some first.")
    if con.execute("SELECT count(*) FROM notes WHERE item_id=?", (item_id,)).fetchone()[0] >= MAX_PER_ITEM:
        raise ValueError(f"{MAX_PER_ITEM} per story is the limit.")
    start = end = 0
    quote = ""
    if block >= 0:
        start, end = int(body["start"]), int(body["end"])
        art = con.execute("SELECT blocks FROM articles WHERE item_id=?", (item_id,)).fetchone()
        if not art:
            raise ValueError("open the story in reading mode first")
        blocks = json.loads(art["blocks"])
        if block >= len(blocks) or not (0 <= start < end <= 8000):
            raise ValueError("bad selection")
        quote = _u16(blocks[block][1], start, end)
        if not quote.strip() or len(quote) > MAX_QUOTE:
            raise ValueError("selection is empty or too long")
        for r in con.execute("SELECT start, end FROM notes WHERE item_id=? AND block=?", (item_id, block)):
            if start < r["end"] and end > r["start"]:
                raise ValueError("that overlaps an existing highlight - tap it to edit")
    elif not note:
        raise ValueError("write a note first")
    else:
        if con.execute("SELECT 1 FROM notes WHERE item_id=? AND block=-1", (item_id,)).fetchone():
            raise ValueError("this story already has a note - edit it instead")
    now = int(time.time())
    cur = con.execute("INSERT INTO notes(item_id, block, start, end, quote, color, note, ts, upd) VALUES(?,?,?,?,?,?,?,?,?)",
                      (item_id, block, start, end, quote, color, note, now, now))
    con.commit()
    return _row(con.execute("SELECT id, item_id, block, start, end, quote, color, note, ts FROM notes WHERE id=?", (cur.lastrowid,)).fetchone())


def update(con, nid, body):
    r = con.execute("SELECT * FROM notes WHERE id=?", (int(nid),)).fetchone()
    if not r:
        raise ValueError("no such note")
    note = str(body["note"]).strip()[:MAX_NOTE] if "note" in body else r["note"]
    color = body["color"] if body.get("color") in COLORS else r["color"]
    if r["block"] == -1 and not note:
        raise ValueError("a story note can't be empty - delete it instead")
    con.execute("UPDATE notes SET note=?, color=?, upd=? WHERE id=?", (note, color, int(time.time()), r["id"]))
    con.commit()
    return _row(con.execute("SELECT id, item_id, block, start, end, quote, color, note, ts FROM notes WHERE id=?", (r["id"],)).fetchone())


def delete(con, nid):
    con.execute("DELETE FROM notes WHERE id=?", (int(nid),))
    con.commit()


def listing(con, q="", limit=200):
    """Everything, newest story first, grouped by story: [{item, notes: [...]}]."""
    where, args = "", []
    q = (q or "").strip()[:80]
    if q:
        where = "WHERE n.note LIKE ? ESCAPE '\\' OR n.quote LIKE ? ESCAPE '\\' OR i.title LIKE ? ESCAPE '\\'"
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        args = [like, like, like]
    rows = con.execute(f"SELECT n.id, n.item_id, n.block, n.start, n.end, n.quote, n.color, n.note, n.ts, i.title, i.url, i.source "
                       f"FROM notes n JOIN items i ON i.id=n.item_id {where} ORDER BY n.upd DESC LIMIT ?", args + [int(limit)]).fetchall()
    out, idx = [], {}
    for r in rows:
        g = idx.get(r["item_id"])
        if g is None:
            g = idx[r["item_id"]] = {"item": {"id": r["item_id"], "title": r["title"], "url": r["url"], "source": r["source"]}, "notes": []}
            out.append(g)
        g["notes"].append({k: r[k] for k in ("id", "block", "start", "end", "quote", "color", "note", "ts")})
    for g in out:
        g["notes"].sort(key=lambda n: (n["block"], n["start"]))
    return {"groups": out, "total": con.execute("SELECT count(*) FROM notes").fetchone()[0]}


def export_md(con):
    d = listing(con, "", 3000)
    lines = ["# Highlights and notes", ""]
    for g in d["groups"]:
        it = g["item"]
        lines += [f"## [{it['title']}]({it['url']})", f"*{it['source']}*", ""]
        for n in g["notes"]:
            if n["quote"]:
                lines.append("> " + n["quote"].replace("\n", "\n> "))
                if n["note"]:
                    lines += ["", n["note"]]
            else:
                lines.append("**Note:** " + n["note"])
            lines.append("")
    return "\n".join(lines)


# ---------- home screen widget ----------


def widget(con, top, visit, issues):
    """Small JSON for the Scriptable home-screen widget. `top` is api_items output, `visit` is api_visit output, `issues` the provider outages."""
    now = int(time.time())
    return {"updated": now,
            "top": [{"id": i["id"], "title": i["title"][:140], "source": i["source"][:30], "age": max(0, now - i["published"]), "rating": i.get("rating") or i.get("importance") or 0}
                    for i in top[:6]],
            "new": (visit or {}).get("new", 0), "new_top": (visit or {}).get("new_top", 0), "later": (visit or {}).get("later", 0),
            "saved": con.execute("SELECT count(*) FROM items WHERE saved=1").fetchone()[0],
            "notes": con.execute("SELECT count(*) FROM notes").fetchone()[0],
            "issues": [i["provider"] for i in issues][:5]}
