#!/usr/bin/env python3
"""ARRL Handbook supplemental content (your own copy): a private, searchable index of the articles, projects and data sheets.

  handbook.py index [--force]     (re)build the index from the files in HANDBOOK_DIR; unchanged files are skipped
  handbook.py ocr                 read the scanned PDFs (no text layer) with tesseract; slow, run once after index
  handbook.py search "query"      try a search from the shell

The files stay where they are (default ~/arrl-handbook, or `handbook_dir` in config.toml). The page text goes into handbook.db (git-ignored,
kept apart from hamai.db). Text comes from pdftotext (poppler); a PDF with no text layer (a scan or a drawing) is still listed and found by
its title, flagged `needs_ocr`.

Copyright: the Handbook is ARRL's. It is private by default: the routes are not in share.PUBLIC_API. You can open it to individual
share links (Sharing tab, per link, off by default): those links get search, page text and page images and Handbook answers in Ask,
never the PDF files (share.handbook_get).
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "handbook.db"
DEFAULT_DIR = Path.home() / "arrl-handbook"
EDITION = "ARRL Handbook (102nd edition) online content"
FILE_TYPES = {".zip": "application/zip", ".exe": "application/octet-stream", ".xls": "application/vnd.ms-excel", ".xlsx":
              "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".ppt": "application/vnd.ms-powerpoint",
              ".txt": "text/plain; charset=utf-8", ".gif": "image/gif", ".jpg": "image/jpeg", ".png": "image/png", ".pdf": "application/pdf"}
SKIP_FILES = {".log", ".idx", ".pdx", ".sid", ".son", ".sgr", ".asc", ".xml", ".ds_store", ".ini", ".db"}   # index/helper files, not content
CALL_RE = re.compile(r"\b[A-Z]{1,2}[0-9Ø][A-Z]{1,3}\b")   # a call sign at the end of a file name is the author
TOP = "Handbook 102 Online Content"
SKIP_PATHS = re.compile(r"^" + TOP + r"/(ARRL Handbook 102 book|Cover \d+|Advertising|BM|Front Section)\.pdf$")   # the whole book again (the chapter PDFs
#   carry the same pages with chapter numbers), covers, ads, a duplicate front section
CHAPTERS = {1: "What is Amateur (Ham) Radio?", 2: "Electrical Fundamentals", 3: "Radio Fundamentals", 4: "Circuits and Components", 5: "RF Techniques",
            6: "Computer Modeling and Simulation", 7: "Power Sources", 8: "DSP and SDR Fundamentals", 9: "Oscillators and Synthesizers",
            10: "Analog and Digital Filtering", 11: "Modulation", 12: "Receiving", 13: "Transmitting", 14: "SDR Design Topics",
            15: "Digital Protocols and Modes", 16: "Amateur Radio Data Platforms", 17: "RF Power Amplifiers", 18: "Repeater Systems",
            19: "Propagation of Radio Signals", 20: "Transmission Lines", 21: "Antennas", 22: "Safe Practices", 23: "Construction Techniques",
            24: "Assembling a Station", 25: "Test Equipment and Measurement", 26: "Troubleshooting and Maintenance", 27: "RFI and EMC",
            28: "Microwaves and Higher"}   # from the chapters' own running footers
HEADING = re.compile(r"^(\d{1,2}\.\d{1,2}(?:\.\d{1,2})?)\s+(?!Chapter \d)([A-Z][^\n]{2,70})$", re.M)   # not the "20.18 Chapter 20" running footer


def base_dir():
    try:
        d = tomllib.load(open(ROOT / "config.toml", "rb")).get("handbook_dir")
    except (OSError, tomllib.TOMLDecodeError):
        d = None
    return Path(os.path.expanduser(d)) if d else DEFAULT_DIR


def connect():
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript("""
CREATE TABLE IF NOT EXISTS docs (id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, title TEXT NOT NULL, author TEXT, chapter INTEGER,
  section TEXT, kind TEXT NOT NULL, pages INTEGER DEFAULT 0, size INTEGER, mtime INTEGER, needs_ocr INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS pages (doc_id INTEGER NOT NULL, page INTEGER NOT NULL, text TEXT NOT NULL, label TEXT, heading TEXT, PRIMARY KEY (doc_id, page));
CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(title, text, doc_id UNINDEXED, page UNINDEXED, tokenize='porter unicode61');
""")
    if "ocr" not in {r[1] for r in c.execute("PRAGMA table_info(docs)")}:
        c.execute("ALTER TABLE docs ADD COLUMN ocr INTEGER DEFAULT 0")   # 1 = text came from OCR (tesseract), not the PDF's own text layer
    return c


TESS = Path.home() / ".local" / "tesseract"   # unpacked from the Debian packages (no sudo needed); a system tesseract works too


def tesseract():
    """(command, env) for tesseract, or None when it is not installed."""
    local = TESS / "usr" / "bin" / "tesseract"
    if local.exists():
        data = next((TESS / "usr" / "share" / "tesseract-ocr").glob("*/tessdata"), None)
        env = {**os.environ, "LD_LIBRARY_PATH": str(TESS / "usr" / "lib" / "aarch64-linux-gnu") + ":" + os.environ.get("LD_LIBRARY_PATH", "")}
        if data:
            env["TESSDATA_PREFIX"] = str(data)
        return str(local), env
    import shutil
    return (shutil.which("tesseract"), dict(os.environ)) if shutil.which("tesseract") else None


def ocr_pages(path, n_pages, max_pages=40):
    """[(page, text)] by rendering each page (pdftoppm, 300 dpi grey) and reading it with tesseract. Slow: about 5-15 s a page on a Pi."""
    t = tesseract()
    if not t:
        return []
    import tempfile
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        for n in range(1, min(n_pages, max_pages) + 1):
            img = Path(tmp) / f"p{n}"
            subprocess.run(["pdftoppm", "-r", "300", "-gray", "-png", "-f", str(n), "-l", str(n), "-singlefile", str(path), str(img)],
                           capture_output=True, timeout=180)
            png = img.with_suffix(".png")
            if not png.exists():
                continue
            r = subprocess.run([t[0], str(png), "-", "-l", "eng", "--psm", "3"], capture_output=True, timeout=300, env=t[1])
            text = re.sub(r"[ \t]+", " ", r.stdout.decode("utf-8", "replace"))
            text = re.sub(r"\n{3,}", "\n\n", text).strip()
            if len(text.split()) >= 5:
                out.append((n, text))
            png.unlink()
    return out


def ocr_missing(limit=None, quiet=False):
    """OCR the documents that have no text layer, replacing their title-only index rows. Returns how many got text."""
    if not tesseract():
        raise SystemExit("tesseract not found (unpack it into ~/.local/tesseract or install tesseract-ocr)")
    con = connect()
    rows = con.execute("SELECT * FROM docs WHERE needs_ocr=1 AND ocr=0 AND kind='pdf' ORDER BY pages").fetchall()[:limit or None]
    done = 0
    for d in rows:
        t0 = time.time()
        pages = ocr_pages(base_dir() / d["path"], d["pages"])
        if not pages:
            con.execute("UPDATE docs SET ocr=-1 WHERE id=?", (d["id"],))   # tried; nothing readable (a pure drawing): don't retry every run
            con.commit()
            continue
        head = f"{d['title']} {d['author'] or ''} {d['section'] or ''}"
        con.execute("DELETE FROM pages WHERE doc_id=?", (d["id"],))
        con.execute("DELETE FROM pages_fts WHERE doc_id=?", (d["id"],))
        con.executemany("INSERT INTO pages(doc_id,page,text,label,heading) VALUES(?,?,?,'','')", [(d["id"], n, t) for n, t in pages])
        con.executemany("INSERT INTO pages_fts(title,text,doc_id,page) VALUES(?,?,?,?)", [(head, t, d["id"], n) for n, t in pages])
        con.execute("UPDATE docs SET ocr=1 WHERE id=?", (d["id"],))
        con.commit()
        done += 1
        if not quiet:
            print(f"  OCR {d['title'][:60]}: {len(pages)}/{d['pages']} pages, {sum(len(t.split()) for _, t in pages)} words ({time.time() - t0:.0f}s)", flush=True)
    return done


def describe(rel):
    """'Supplemental Content/Chapter 21/Projects for HF/A Wideband 80-Meter Dipole N6LF.pdf' -> (title, author, chapter, section)."""
    parts = Path(rel).parts
    stem = Path(rel).stem.replace("_", " ").strip()
    m = re.fullmatch(TOP + r"/Chapter (\d+)\.pdf", rel)
    if m:   # a chapter of the book itself
        n = int(m.group(1))
        return f"Chapter {n}: {CHAPTERS.get(n, '')}".rstrip(": "), "", n, "Book"
    if len(parts) == 2 and parts[0] == TOP:
        return stem, "", None, "Book"
    chapter = next((int(m.group(1)) for p in parts for m in [re.fullmatch(r"Chapter (\d+)", p)] if m), None)
    folders = [p for p in parts[:-1] if p not in ("Handbook 102 Online Content", "Supplemental Content") and not re.fullmatch(r"Chapter \d+", p)]
    section = " / ".join(folders) or ("General" if chapter is None else "")
    title, author = stem, ""
    if " - " in stem:
        title, author = stem.rsplit(" - ", 1)
    else:
        m = re.search(r"\s+((?:" + CALL_RE.pattern + r")(?:\s+and\s+(?:" + CALL_RE.pattern + r"))?)$", stem)
        if m:
            title, author = stem[:m.start()], m.group(1)
    return title.strip(), author.strip(), chapter, section


def chapter_headings(text, chapter):
    """Section headings on a book page ('21.3.2', 'Full-Size Vertical'), only numbered within this chapter (not '37.5 A-hr ...' from a
    table) and not a run-on sentence. The Contents page lists every heading of the chapter, so it gives none."""
    if not chapter or text.lstrip().startswith("Contents"):
        return []
    return [(n, t.strip()) for n, t in HEADING.findall(text) if n.split(".")[0] == str(chapter) and len(t.split()) <= 9 and not t.rstrip().endswith((".", ","))]


def rebuild_headings():
    """Recompute page headings from the stored text (no PDF re-read, keeps OCR text)."""
    con = connect()
    for d in con.execute("SELECT id, chapter FROM docs WHERE section='Book' AND chapter IS NOT NULL").fetchall():
        last = ""
        for p in con.execute("SELECT page, text FROM pages WHERE doc_id=? ORDER BY page", (d["id"],)).fetchall():
            hs = chapter_headings(p["text"], d["chapter"])
            here = f"{hs[0][0]} {hs[0][1]}" if hs else last
            if hs:
                last = f"{hs[-1][0]} {hs[-1][1]}"
            con.execute("UPDATE pages SET heading=? WHERE doc_id=? AND page=?", (here, d["id"], p["page"]))
    con.commit()


def page_label(text, chapter, n):
    """The printed page number ('20.15') from a book page's running footer/header, else chapter.(n-1); '' outside the book chapters."""
    if not chapter:
        return ""
    for chunk in (text[-80:], text[:40]):
        m = re.search(r"(?<![\d.])" + str(chapter) + r"\.(\d{1,3})(?![\d.])", chunk)
        if m:
            return f"{chapter}.{m.group(1)}"
    return f"{chapter}.{max(1, n - 1)}"


def pdf_pages(path):
    """[(page number, text)] from pdftotext; pages split on form feeds."""
    r = subprocess.run(["pdftotext", "-q", "-enc", "UTF-8", str(path), "-"], capture_output=True, timeout=180)
    text = r.stdout.decode("utf-8", "replace")
    out = []
    for n, t in enumerate(text.split("\f"), 1):
        t = re.sub(r"[ \t]+", " ", t)
        t = re.sub(r"\n{3,}", "\n\n", t).strip()
        if t:
            out.append((n, t))
    return out


def index(force=False, quiet=False):
    base = base_dir()
    if not base.is_dir():
        raise SystemExit(f"Handbook folder not found: {base} (set handbook_dir in config.toml)")
    con = connect()
    seen, added, skipped = set(), 0, 0
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.name.startswith("."):
            continue
        ext = path.suffix.lower()
        if ext in SKIP_FILES or (ext not in FILE_TYPES and ext not in (".doc", ".docx", ".rtf", ".bas", ".c", ".hex", ".ino", ".asm")):
            continue
        rel = str(path.relative_to(base))
        if SKIP_PATHS.match(rel):
            continue
        seen.add(rel)
        st = path.stat()
        old = con.execute("SELECT id, size, mtime FROM docs WHERE path=?", (rel,)).fetchone()
        if old and not force and old["size"] == st.st_size and old["mtime"] == int(st.st_mtime):
            skipped += 1
            continue
        title, author, chapter, section = describe(rel)
        pages = pdf_pages(path) if ext == ".pdf" else []
        words = sum(len(t.split()) for _, t in pages)
        n_pages = 0
        if ext == ".pdf":
            info = subprocess.run(["pdfinfo", str(path)], capture_output=True, timeout=60).stdout.decode("utf-8", "replace")
            m = re.search(r"^Pages:\s+(\d+)", info, re.M)
            n_pages = int(m.group(1)) if m else len(pages)
        needs_ocr = int(ext == ".pdf" and words < 15 * max(1, n_pages))   # under ~15 words a page: a scan or a drawing
        if old:
            con.execute("DELETE FROM pages WHERE doc_id=?", (old["id"],))
            con.execute("DELETE FROM pages_fts WHERE doc_id=?", (old["id"],))
            con.execute("UPDATE docs SET title=?, author=?, chapter=?, section=?, kind=?, pages=?, size=?, mtime=?, needs_ocr=?, ocr=0 WHERE id=?",
                        (title, author, chapter, section, "pdf" if ext == ".pdf" else "file", n_pages, st.st_size, int(st.st_mtime), needs_ocr, old["id"]))
            did = old["id"]
        else:
            did = con.execute("INSERT INTO docs(path,title,author,chapter,section,kind,pages,size,mtime,needs_ocr) VALUES(?,?,?,?,?,?,?,?,?,?)",
                              (rel, title, author, chapter, section, "pdf" if ext == ".pdf" else "file", n_pages, st.st_size, int(st.st_mtime), needs_ocr)).lastrowid
        head = f"{title} {author} {section}"
        book = section == "Book" and chapter
        last_head = ""
        prow = []
        for n, t in pages:
            hs = chapter_headings(t, chapter) if book else []
            head_here = f"{hs[0][0]} {hs[0][1].strip()}" if hs else last_head
            if hs:
                last_head = f"{hs[-1][0]} {hs[-1][1].strip()}"
            prow.append((did, n, t, page_label(t, chapter, n) if book else "", head_here if book else ""))
        con.executemany("INSERT INTO pages(doc_id,page,text,label,heading) VALUES(?,?,?,?,?)", prow)
        rows = [(head, t, did, n) for n, t in pages] or [(head, head, did, 1)]   # no text layer: still findable by title
        con.executemany("INSERT INTO pages_fts(title,text,doc_id,page) VALUES(?,?,?,?)", rows)
        con.commit()
        added += 1
        if not quiet and added % 25 == 0:
            print(f"  {added} indexed…", flush=True)
    gone = [r["id"] for r in con.execute("SELECT id, path FROM docs") if r["path"] not in seen]
    for did in gone:
        con.execute("DELETE FROM pages WHERE doc_id=?", (did,))
        con.execute("DELETE FROM pages_fts WHERE doc_id=?", (did,))
        con.execute("DELETE FROM docs WHERE id=?", (did,))
    con.commit()
    con.execute("INSERT INTO pages_fts(pages_fts) VALUES('optimize')")
    con.commit()
    return {"indexed": added, "unchanged": skipped, "removed": len(gone), **stats(con)}


def stats(con=None):
    con = con or connect()
    r = con.execute("SELECT count(*) n, sum(kind='pdf') pdfs, sum(pages) pages, sum(needs_ocr=1 AND ocr!=1) ocr, sum(ocr=1) ocrd FROM docs").fetchone()
    return {"docs": r["n"] or 0, "pdfs": r["pdfs"] or 0, "pages": r["pages"] or 0, "needs_ocr": r["ocr"] or 0, "ocr_done": r["ocrd"] or 0}


def available():
    return DB.exists() and stats()["docs"] > 0


STOP = set("how do does did i my me we our you your the a an to of for what which is are was can could should would will with on in at it its "
           "and or be use using used about from into this that there their best way ways make get need want tell explain build building".split())


def fts_query(text, any_word=False):
    words = [w for w in re.findall(r"[\w.+\-]+", text.lower()) if len(w) > 1 and w not in STOP][:10]
    if not words:
        return None
    quoted = ['"' + w.replace('"', "") + '"' for w in words]
    quoted[-1] += "*"
    return (" OR " if any_word else " ").join(quoted)


def _doc(r):
    return {"doc": r["id"], "title": r["title"], "author": r["author"] or "", "chapter": r["chapter"], "section": r["section"] or "",
            "kind": r["kind"], "pages": r["pages"], "needs_ocr": bool(r["needs_ocr"]) and r["ocr"] != 1, "ocr": r["ocr"] == 1, "ext": Path(r["path"]).suffix.lower().lstrip(".")}


def search(q, limit=20):
    """Best pages for q, at most two per document: [{doc, title, author, chapter, section, page, snippet, ...}]."""
    con = connect()
    out, per = [], {}
    for any_word in (False, True):   # all words first; if that finds nothing, any word
        fq = fts_query(q, any_word)
        if not fq:
            return []
        try:
            rows = con.execute("SELECT doc_id, page, snippet(pages_fts, 1, '⁣', '⁤', ' … ', 24) snip, bm25(pages_fts, 6.0, 1.0) score "
                               "FROM pages_fts WHERE pages_fts MATCH ? ORDER BY score LIMIT 200", (fq,)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        if rows:
            break
    docs, same = {}, {}
    for r in rows:
        d = int(r["doc_id"])
        if d not in docs:
            docs[d] = con.execute("SELECT * FROM docs WHERE id=?", (d,)).fetchone()
        key = (docs[d]["title"].lower(), docs[d]["pages"])   # one article filed under two chapters: show it once
        d = same.setdefault(key, d)
        if per.get(d, 0) >= 2 or (int(r["doc_id"]) != d):
            continue
        per[d] = per.get(d, 0) + 1
        if d not in docs:
            docs[d] = con.execute("SELECT * FROM docs WHERE id=?", (d,)).fetchone()
        lab = con.execute("SELECT label, heading FROM pages WHERE doc_id=? AND page=?", (d, int(r["page"]))).fetchone()
        out.append({**_doc(docs[d]), "page": int(r["page"]), "label": (lab["label"] if lab else "") or "", "heading": (lab["heading"] if lab else "") or "",
                    "snippet": r["snip"]})
        if len(out) >= limit:
            break
    return out


def browse():
    """Everything, grouped by chapter: [{chapter, docs: [...]}] (chapter None = general sections)."""
    con = connect()
    groups = {}
    for r in con.execute("SELECT * FROM docs ORDER BY chapter IS NULL, chapter, section, title"):
        groups.setdefault(r["chapter"], []).append(_doc(r))
    return [{"chapter": k, "docs": v} for k, v in groups.items()]


def page(doc, n):
    con = connect()
    d = con.execute("SELECT * FROM docs WHERE id=?", (int(doc),)).fetchone()
    if not d:
        raise ValueError("no such document")
    r = con.execute("SELECT text, label, heading FROM pages WHERE doc_id=? AND page=?", (d["id"], int(n))).fetchone()
    return {**_doc(d), "page": int(n), "text": r["text"] if r else "", "label": (r["label"] if r else "") or "", "heading": (r["heading"] if r else "") or ""}


def cite(r):
    """'ARRL Handbook, ch. 20 Transmission Lines, p. 20.15 (20.4.2 ...)' or '... online content, ch. 21, "A Wideband 80-Meter Dipole", p. 2'."""
    if r["section"] == "Book" and r["chapter"]:
        return f"ARRL Handbook, ch. {r['chapter']} {CHAPTERS.get(r['chapter'], '')}, p. {r['label'] or r['page']}" + (f" ({r['heading']})" if r.get("heading") else "")
    where = f"ch. {r['chapter']}, " if r["chapter"] else ""
    return f"ARRL Handbook online content, {where}\"{r['title']}\"" + (f" by {r['author']}" if r["author"] else "") + f", p. {r['page']}"


def file_path(doc):
    """The original file for a document, resolved safely inside the Handbook folder: (path, content type)."""
    d = connect().execute("SELECT path FROM docs WHERE id=?", (int(doc),)).fetchone()
    if not d:
        raise ValueError("no such document")
    base = base_dir().resolve()
    p = (base / d["path"]).resolve()
    if base not in p.parents or not p.is_file():
        raise ValueError("file missing")
    return p, FILE_TYPES.get(p.suffix.lower(), "application/octet-stream")


CACHE = Path.home() / ".cache" / "hamai-handbook"
WIDTHS = (800, 1200, 1600)


def page_image(doc, n, width=1200):
    """PNG bytes of one PDF page rendered at `width` pixels (pdftoppm), cached on disk. For the in-app page viewer."""
    width = min(WIDTHS, key=lambda w: abs(w - int(width)))
    path, ctype = file_path(doc)
    if ctype != "application/pdf":
        raise ValueError("not a PDF")
    pages = connect().execute("SELECT pages FROM docs WHERE id=?", (int(doc),)).fetchone()[0] or 1
    n = int(n)
    if not 1 <= n <= pages:
        raise ValueError("no such page")
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / f"{int(doc)}-{n}-{width}.png"
    if not out.exists():
        tmp = CACHE / f".{os.getpid()}-{int(doc)}-{n}-{width}"
        subprocess.run(["pdftoppm", "-png", "-f", str(n), "-l", str(n), "-singlefile", "-scale-to-x", str(width), "-scale-to-y", "-1",
                        str(path), str(tmp)], capture_output=True, timeout=120)
        png = tmp.with_suffix(".png")
        if not png.exists():
            raise ValueError("could not render that page")
        png.replace(out)
    return out.read_bytes()


def term_names(term):
    """'EFHW (End-Fed Half-Wave) antenna' -> ['EFHW antenna', 'End-Fed Half-Wave', 'EFHW']; 'rtl-sdr' -> ['rtl-sdr']."""
    m = re.match(r"^(.*?)\s*\((.*?)\)\s*(.*)$", term)
    if not m:
        return [term]
    base, inner, tail = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
    return [x for x in dict.fromkeys([f"{base} {tail}".strip(), inner, base]) if len(x) >= 2]


def best_book_page(term, con=None):
    """The book page that is most about `term`: a page of the 28 chapters where the phrase is in the section heading or appears at
    least twice, ranked by bm25. None when the book does not really cover it (so a tag like 'pota' gets no link)."""
    con = con or connect()
    for name in term_names(term):
        words = re.findall(r"[\w]+", name.lower())
        if not words or (len(words) == 1 and len(words[0]) < 3):
            continue
        phrase = '"' + " ".join(words) + '"'
        try:
            rows = con.execute("SELECT f.doc_id, f.page, bm25(pages_fts, 6.0, 1.0) score FROM pages_fts f JOIN docs d ON d.id=f.doc_id "
                               "WHERE pages_fts MATCH ? AND d.section='Book' AND d.chapter IS NOT NULL ORDER BY score LIMIT 12", ("text:" + phrase,)).fetchall()
        except sqlite3.OperationalError:
            continue
        rx = re.compile(r"(?<![\w])" + r"[\s-]+".join(map(re.escape, words)) + r"(?![\w])", re.I)
        spread = con.execute("SELECT count(*) FROM pages_fts f JOIN docs d ON d.id=f.doc_id WHERE pages_fts MATCH ? AND d.section='Book'",
                             ("text:" + phrase,)).fetchone()[0]
        best = None
        for r in rows:
            pg = con.execute("SELECT text, label, heading FROM pages WHERE doc_id=? AND page=?", (r["doc_id"], r["page"])).fetchone()
            if not pg or pg["text"].lstrip().startswith("Contents"):
                continue
            in_head = bool(rx.search(re.sub(r"^[\d.]+\s*", "", pg["heading"] or "")))
            n = len(rx.findall(pg["text"]))
            if not in_head and (n < 3 or spread > MAX_SPREAD):   # a word all over the book ('antenna', 'net') only links to a section named for it
                continue
            key = (in_head, n)
            if best is None or key > best[0]:
                best = (key, r, pg)
        if best:
            _, r, pg = best
            d = con.execute("SELECT chapter FROM docs WHERE id=?", (r["doc_id"],)).fetchone()
            return {"doc": int(r["doc_id"]), "page": int(r["page"]), "label": pg["label"] or "", "heading": pg["heading"] or "",
                    "chapter": d["chapter"], "chapter_title": CHAPTERS.get(d["chapter"], "")}
    return None


MAX_SPREAD = 60   # a phrase on more book pages than this is too general for a link unless a section heading names it
_links = {"ts": 0, "key": None, "map": {}}


def links(terms):
    """{term (lowercase): best_book_page} for the terms the book covers. Cached in memory for a day per term list."""
    terms = sorted({t.strip().lower() for t in terms if t and len(t.strip()) >= 2})
    key = hash(tuple(terms))
    if _links["key"] == key and time.time() - _links["ts"] < 86400:
        return _links["map"]
    if not available():
        return {}
    con = connect()
    out = {}
    for t in terms:
        hit = best_book_page(t, con)
        if hit:
            out[t] = hit
    _links.update(ts=time.time(), key=key, map=out)
    return out


def _num(n):
    return tuple(int(x) for x in n.split("."))


def sections(con=None):
    """Every numbered (sub)section of the book in reading order: [{chapter, number, title, doc, page, label}]. A heading counts only
    where it moves forward in the numbering, so a cross-reference ('see 2.7 Inductance') on an earlier page is not taken as the start."""
    con = con or connect()
    out = []
    for d in con.execute("SELECT id, chapter FROM docs WHERE section='Book' AND chapter IS NOT NULL ORDER BY chapter").fetchall():
        last = (d["chapter"],)
        for p in con.execute("SELECT page, text, label FROM pages WHERE doc_id=? ORDER BY page", (d["id"],)).fetchall():
            for n, t in chapter_headings(p["text"], d["chapter"]):
                if _num(n) > last:
                    last = _num(n)
                    out.append({"chapter": d["chapter"], "number": n, "title": t, "doc": d["id"], "page": p["page"], "label": p["label"] or ""})
    return out


def section_text(sec, nxt=None, chars=1800):
    """The opening of a section: from its heading to the next heading (or `chars`), across a page break if needed."""
    con = connect()
    text = ""
    for pg in (sec["page"], sec["page"] + 1):
        r = con.execute("SELECT text FROM pages WHERE doc_id=? AND page=?", (sec["doc"], pg)).fetchone()
        if r:
            text += ("\n" if text else "") + r["text"]
    i = text.find(sec["number"] + " " + sec["title"][:20])
    body = text[i + len(sec["number"]) + 1 + len(sec["title"]):] if i >= 0 else text
    if nxt and nxt.get("doc") == sec["doc"]:
        j = body.find(nxt["number"] + " " + nxt["title"][:20])
        if j > 0:
            body = body[:j]
    body = body.strip()
    return body[:chars].rsplit(" ", 1)[0] + "…" if len(body) > chars else body


def daily(action="", chapter=None, today=None):
    """Handbook section of the day: one subsection a day in book order. action: '' (today's), 'next', 'prev', 'chapter' (jump)."""
    con = connect()
    con.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
    secs = sections(con)
    if not secs:
        return None
    today = today or time.strftime("%Y-%m-%d")
    row = con.execute("SELECT v FROM kv WHERE k='daily'").fetchone()
    st = json.loads(row[0]) if row else {"idx": 0, "day": today}
    if st["day"] != today and not action:   # a new day: move on one section
        st = {"idx": st["idx"] + 1, "day": today}
    if action == "next":
        st["idx"] += 1
    elif action == "prev":
        st["idx"] -= 1
    elif action == "chapter" and chapter:
        st["idx"] = next((k for k, x in enumerate(secs) if x["chapter"] == int(chapter)), st["idx"])
    st["idx"] %= len(secs)
    st["day"] = today
    con.execute("INSERT OR REPLACE INTO kv VALUES('daily', ?)", (json.dumps(st),))
    con.commit()
    sec = secs[st["idx"]]
    nxt = secs[st["idx"] + 1] if st["idx"] + 1 < len(secs) else None
    return {**sec, "chapter_title": CHAPTERS.get(sec["chapter"], ""), "text": section_text(sec, nxt), "idx": st["idx"], "total": len(secs)}


def section_at(idx, today=None):
    """Section of the day for a share link: the same date-based pick for every viewer (idx None = today's), no state kept.
    Your own Coach card keeps its own place (daily())."""
    secs = sections()
    if not secs:
        return None
    if idx is None:
        from datetime import date
        idx = (date.fromisoformat(today) if today else date.today()).toordinal() - date(2026, 1, 1).toordinal()
    idx = int(idx) % len(secs)
    sec = secs[idx]
    nxt = secs[idx + 1] if idx + 1 < len(secs) else None
    return {**sec, "chapter_title": CHAPTERS.get(sec["chapter"], ""), "text": section_text(sec, nxt), "idx": idx, "total": len(secs)}


def context(q, n=4, chars=900):
    """Ask context: the best few pages as numbered excerpts with a citation each. [] when nothing matches or no index."""
    if not available():
        return []
    out = []
    for r in search(q, limit=n):
        text = page(r["doc"], r["page"])["text"]
        terms = [w for w in re.findall(r"[a-z0-9]{3,}", q.lower())]
        at = min([i for i in (text.lower().find(t) for t in terms) if i >= 0] or [0])
        start = max(0, at - chars // 3)
        out.append({"cite": cite(r), "doc": r["doc"], "page": r["page"], "title": r["title"],
                    "text": ("…" if start else "") + text[start:start + chars].strip() + "…"})
    return out


def main():
    if sys.argv[1:2] == ["index"]:
        t = time.time()
        s = index(force="--force" in sys.argv)
        print(f"handbook: {s['indexed']} indexed, {s['unchanged']} unchanged, {s['removed']} removed; "
              f"{s['docs']} documents, {s['pages']} pages, {s['needs_ocr']} without a text layer ({time.time() - t:.0f}s)")
    elif sys.argv[1:2] == ["headings"]:
        rebuild_headings()
        print("handbook: section headings rebuilt")
    elif sys.argv[1:2] == ["ocr"]:
        t = time.time()
        n = ocr_missing()
        print(f"handbook: OCR added text to {n} documents ({time.time() - t:.0f}s); {stats()['needs_ocr']} still without text")
    elif sys.argv[1:2] == ["search"]:
        for r in search(" ".join(sys.argv[2:])):
            print(f"{cite(r)[:95]:95} | {r['snippet'][:80].replace(chr(10), ' ')}")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
