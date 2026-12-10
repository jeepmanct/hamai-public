#!/usr/bin/env python3
"""Search by meaning. Every story gets a 384-number "meaning vector" (BAAI/bge-small, runs locally, no API cost); a search is
embedded the same way and stories are ranked by cosine similarity, so "cheap antenna for an apartment" finds a story that says
"stealth balcony vertical for 20 meters" without sharing a single word.

  semantic.py index [--limit N]     embed stories that are new or changed (enrich.py calls this after every run)
  semantic.py search "text"         try a search from the shell

What gets embedded per story: title, summary (or snippet), tags, the text of your own notes and highlights on it, and the opening
of the saved reader copy when there is one. So things you noted or read are findable by what you wrote, too.
The model runs in a separate process from .venv-embed (embed_worker.py), started on demand and gone after 5 idle minutes.
If it cannot start, callers fall back to plain keyword search.
"""
import hashlib
import json
import subprocess
import sys
import threading
import time

import numpy as np

import db

ROOT = db.ROOT
PY = ROOT / ".venv-embed" / "bin" / "python"
MODEL = "bge-small-en-v1.5"
MIN_SCORE = 0.50     # absolute floor on cosine similarity
BAND = 0.14          # ...and stay within this much of the best match, so a search returns a focused set
SCHEMA = """CREATE TABLE IF NOT EXISTS embeddings (
  item_id INTEGER PRIMARY KEY, h TEXT NOT NULL, model TEXT NOT NULL, vec BLOB NOT NULL)"""


class Worker:
    """One long-lived embedding subprocess, restarted if it dies. Calls are serialised."""
    def __init__(self):
        self.p, self.lock = None, threading.Lock()

    def _start(self):
        if not PY.exists():
            raise RuntimeError("semantic search is not installed (.venv-embed missing)")
        self.p = subprocess.Popen([str(PY), str(ROOT / "embed_worker.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, cwd=str(ROOT))
        if not self._readline(120).get("ready"):
            raise RuntimeError("embedding worker did not start")

    def _readline(self, timeout):
        out = {}

        def rd():
            line = self.p.stdout.readline()
            if line:
                out.update(json.loads(line))
        t = threading.Thread(target=rd, daemon=True)
        t.start()
        t.join(timeout)
        if t.is_alive() or not out:
            self.p.kill()
            raise RuntimeError("embedding worker timed out or exited")
        return out

    def embed(self, texts, query=False):
        with self.lock:
            for attempt in (1, 2):
                try:
                    if self.p is None or self.p.poll() is not None:
                        self._start()
                    self.p.stdin.write(json.dumps({"texts": texts, "query": query}) + "\n")
                    self.p.stdin.flush()
                    vecs = np.array(self._readline(180 if len(texts) > 4 else 60)["vecs"], dtype=np.float32)
                    n = np.linalg.norm(vecs, axis=1, keepdims=True)
                    return vecs / np.where(n == 0, 1, n)
                except Exception:
                    if self.p is not None:
                        self.p.kill()
                    self.p = None
                    if attempt == 2:
                        raise


_worker = Worker()


def doc_text(con, r):
    """The text that stands for one story. r is an items row."""
    parts = [r["title"], (r["summary"] or r["snippet"] or "")[:700]]
    try:
        tags = json.loads(r["tags"] or "[]")
        if tags:
            parts.append(" ".join(tags[:8]))
    except Exception:
        pass
    mine = [f"{n['quote']} {n['note']}".strip() for n in con.execute("SELECT quote, note FROM notes WHERE item_id=? ORDER BY ts LIMIT 8", (r["id"],))]
    if mine:
        parts.append("My notes: " + " ".join(mine)[:600])
    a = con.execute("SELECT blocks FROM articles WHERE item_id=?", (r["id"],)).fetchone()
    if a:
        try:
            parts.append(" ".join(b[1] for b in json.loads(a[0]) if len(b) > 1 and b[0] == "p")[:900])
        except Exception:
            pass
    return "\n".join(p for p in parts if p)[:2000]


EMBED_DAYS = 45      # older stories lose their meaning vector (the table is the biggest part of the database); saved, noted, voted-on and rated ones keep theirs
RECHECK_DAYS = 3     # recent stories are re-read every run, because enrichment changes their summary after they were first embedded


def _keep_sql(con):
    """Stories whose vectors are kept whatever their age: saved, noted, voted on (the taste model trains on them) or in the answer key."""
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    parts = ["SELECT id FROM items WHERE saved=1"] if "items" in have else []
    parts += [f"SELECT item_id FROM {t}" for t in ("notes", "feedback", "gold") if t in have]
    return " UNION ".join(parts) or "SELECT -1"


def prune(con, days=EMBED_DAYS):
    """Drop vectors of stories older than `days` that nobody kept. Returns how many were removed."""
    con.execute(SCHEMA)
    cut = int(time.time()) - days * 86400
    cur = con.execute(f"DELETE FROM embeddings WHERE item_id IN (SELECT id FROM items WHERE published<? AND id NOT IN ({_keep_sql(con)}))", (cut,))
    return cur.rowcount


def index_new(con, limit=400, days=EMBED_DAYS):
    """Embed recent stories that are missing or whose text changed (and prune old vectors). Returns how many were embedded."""
    con.execute(SCHEMA)
    con.execute("DELETE FROM embeddings WHERE item_id NOT IN (SELECT id FROM items) OR model != ?", (MODEL,))
    prune(con, days)
    have = {r[0]: r[1] for r in con.execute("SELECT item_id, h FROM embeddings")}
    now = int(time.time())
    keep = _keep_sql(con)
    cand = {}
    for r in con.execute(f"SELECT items.* FROM items LEFT JOIN embeddings e ON e.item_id=items.id WHERE e.item_id IS NULL "
                         f"AND (items.published>=? OR items.id IN ({keep}))", (now - days * 86400,)):
        cand[r["id"]] = r
    for r in con.execute("SELECT * FROM items WHERE published>=? OR id IN (SELECT item_id FROM notes) OR id IN (SELECT item_id FROM articles)",
                         (now - RECHECK_DAYS * 86400,)):
        cand[r["id"]] = r
    todo = []
    for r in sorted(cand.values(), key=lambda r: -r["published"]):
        text = doc_text(con, r)
        h = hashlib.sha1(text.encode()).hexdigest()[:16]
        if have.get(r["id"]) != h:
            todo.append((r["id"], h, text))
            if len(todo) >= limit:
                break
    con.commit()   # no write lock held while the model runs
    for i in range(0, len(todo), 32):
        chunk = todo[i:i + 32]
        vecs = _worker.embed([t for _, _, t in chunk])
        for (iid, h, _), v in zip(chunk, vecs):
            con.execute("INSERT OR REPLACE INTO embeddings(item_id,h,model,vec) VALUES(?,?,?,?)", (iid, h, MODEL, v.tobytes()))
        con.commit()
    return len(todo)


def rank(con, text, ids, limit=200):
    """ids: candidate story ids (already filtered by days/category/etc.). Returns [(id, score)] best first; raises if the model is unavailable."""
    text = " ".join(str(text).split())[:300]
    if not text or not ids:
        return []
    q = _worker.embed([text], query=True)[0]
    out = []
    ids = list(ids)
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for iid, blob in con.execute(f"SELECT item_id, vec FROM embeddings WHERE item_id IN ({','.join('?' * len(part))})", part):
            out.append((iid, float(np.frombuffer(blob, dtype=np.float32) @ q)))
    out.sort(key=lambda x: -x[1])
    if not out:
        return []
    floor = max(MIN_SCORE, out[0][1] - BAND)
    return [x for x in out if x[1] >= floor][:limit]


def similar(con, item_id, days=45, limit=8, floor=0.74):
    """Stories closest in meaning to item_id: [(id, score)] best first, without the story itself, its duplicates (same group)
    or its own developing-story thread (those are on its Timeline already). Uses stored vectors only: no model call."""
    r = con.execute("SELECT e.vec, i.group_id, i.thread_id FROM embeddings e JOIN items i ON i.id=e.item_id WHERE e.item_id=?", (item_id,)).fetchone()
    if not r:
        return []
    q = np.frombuffer(r[0], dtype=np.float32)
    head = r[1] or item_id
    rows = con.execute("SELECT e.item_id, e.vec FROM embeddings e JOIN items i ON i.id=e.item_id WHERE i.published>=? AND i.id!=? "
                       "AND (i.group_id IS NULL OR i.group_id=i.id) AND i.id!=? AND COALESCE(i.group_id, 0)!=? AND (? IS NULL OR i.thread_id IS NULL OR i.thread_id!=?)",
                       (int(time.time()) - days * 86400, item_id, head, head, r[2], r[2])).fetchall()
    if not rows:
        return []
    ids = [x[0] for x in rows]
    m = np.frombuffer(b"".join(x[1] for x in rows), dtype=np.float32).reshape(len(rows), -1)
    sc = m @ q
    order = np.argsort(-sc)[:limit]
    return [(ids[k], float(sc[k])) for k in order if sc[k] >= floor]


if __name__ == "__main__":
    c = db.connect()
    if sys.argv[1:2] == ["index"]:
        lim = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else 400
        print("embedded", index_new(c, lim))
    elif sys.argv[1:2] == ["search"]:
        ids = [r[0] for r in c.execute("SELECT item_id FROM embeddings")]
        for iid, s in rank(c, " ".join(sys.argv[2:]), ids, 10):
            print(round(s, 3), c.execute("SELECT title, source FROM items WHERE id=?", (iid,)).fetchone()[0][:100])
    else:
        sys.exit(__doc__)
