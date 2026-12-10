import os
import sqlite3
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "hamai.db"


def offdisk():
    """(backup dir, mount point) of the optional second disk from config.toml (offdisk_dir / offdisk_mount), or None when not configured."""
    import tomllib
    try:
        cfg = tomllib.load(open(ROOT / "config.toml", "rb"))
    except OSError:
        return None
    if not cfg.get("offdisk_dir"):
        return None
    d = Path(cfg["offdisk_dir"]).expanduser()
    return d, Path(cfg.get("offdisk_mount") or d.parent).expanduser()

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY,
  url TEXT UNIQUE NOT NULL,
  title TEXT NOT NULL,
  source TEXT NOT NULL,
  kind TEXT NOT NULL,
  published INTEGER NOT NULL,   -- unix UTC
  fetched INTEGER NOT NULL,
  snippet TEXT DEFAULT '',
  summary TEXT DEFAULT '',
  category TEXT DEFAULT '',
  tags TEXT DEFAULT '[]',
  importance INTEGER DEFAULT 0, -- 0 = not scored, 1-5
  enriched INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS items_pub ON items(published DESC);
CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY,
  ts INTEGER NOT NULL,
  purpose TEXT NOT NULL,
  model TEXT NOT NULL,
  input_tokens INTEGER DEFAULT 0,
  output_tokens INTEGER DEFAULT 0,
  cache_read INTEGER DEFAULT 0,
  cache_write INTEGER DEFAULT 0,
  cost_usd REAL DEFAULT 0,
  estimated INTEGER DEFAULT 0   -- 1 = backfilled from logs, not measured
);
CREATE INDEX IF NOT EXISTS usage_ts ON usage(ts);
CREATE TABLE IF NOT EXISTS sources (
  name TEXT PRIMARY KEY,
  kind TEXT,
  last_run INTEGER,
  last_ok INTEGER,
  last_error TEXT DEFAULT '',
  last_count INTEGER DEFAULT 0,
  last_new INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS glossary (
  term TEXT PRIMARY KEY,
  definition TEXT NOT NULL,
  added INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS lessons (
  day TEXT PRIMARY KEY,
  term TEXT NOT NULL,
  text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS topics (
  tag TEXT NOT NULL,
  day TEXT NOT NULL,
  text TEXT NOT NULL,
  PRIMARY KEY (tag, day)
);
CREATE TABLE IF NOT EXISTS follows (
  term TEXT PRIMARY KEY,
  added INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS trial_follows (   -- names the triage tool is trying: no alerts or ranking until a story about one proves useful; dropped after 21 idle days (outcomes.settle_trials)
  term TEXT PRIMARY KEY,
  since INTEGER NOT NULL,
  disc_id INTEGER
);
CREATE TABLE IF NOT EXISTS discoveries (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,           -- source (older rows from the AI-news days used other kinds)
  key TEXT UNIQUE NOT NULL,     -- stable identity so nothing is proposed twice
  name TEXT NOT NULL,
  url TEXT NOT NULL,            -- page to look at (for a source: the feed URL is in extra)
  blurb TEXT DEFAULT '',
  evidence TEXT DEFAULT '',     -- why it surfaced, in facts (stars, likes, mentions)
  extra TEXT DEFAULT '',        -- source: feed URL
  score INTEGER DEFAULT 0,      -- 0-10
  status TEXT DEFAULT 'new',    -- new | accepted | dismissed
  ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS disc_status ON discoveries(status, score DESC);
CREATE TABLE IF NOT EXISTS saved_searches (
  id INTEGER PRIMARY KEY,
  q TEXT UNIQUE NOT NULL,
  created INTEGER NOT NULL,
  last_id INTEGER NOT NULL DEFAULT 0   -- newest item id already considered, so only newer matches alert
);
CREATE TABLE IF NOT EXISTS clicks (
  item_id INTEGER NOT NULL,
  day TEXT NOT NULL,
  n INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (item_id, day)
);
CREATE TABLE IF NOT EXISTS briefings (
  week TEXT PRIMARY KEY,         -- ISO year-week of the story window's end
  topics TEXT NOT NULL,          -- JSON [{tag, text, items:[{id,title,url,source}]}]
  ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS status (
  provider TEXT PRIMARY KEY,
  indicator TEXT NOT NULL,       -- none | minor | major | critical | unknown
  description TEXT DEFAULT '',
  detail TEXT DEFAULT '',        -- affected components / active incidents
  url TEXT DEFAULT '',
  checked INTEGER NOT NULL,
  streak INTEGER DEFAULT 0       -- consecutive polls with the current non-none indicator (alerts need 2)
);
CREATE TABLE IF NOT EXISTS digests (
  id INTEGER PRIMARY KEY,
  day TEXT NOT NULL,
  kind TEXT NOT NULL,            -- daily | weekly
  subject TEXT NOT NULL,
  html TEXT NOT NULL,
  ts INTEGER NOT NULL,
  UNIQUE(day, kind)
);
CREATE TABLE IF NOT EXISTS scan_log (
  id INTEGER PRIMARY KEY,
  ts INTEGER NOT NULL,
  finder TEXT NOT NULL,
  found INTEGER DEFAULT 0,
  note TEXT DEFAULT ''           -- error text when a scan failed
);
CREATE TABLE IF NOT EXISTS notif_queue (
  id INTEGER PRIMARY KEY,
  ts INTEGER NOT NULL,
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  message TEXT DEFAULT '',
  click TEXT DEFAULT '',
  tags TEXT DEFAULT '',
  reason TEXT NOT NULL            -- quiet (held during quiet hours) | digest (batched by your setting)
);
CREATE TABLE IF NOT EXISTS jobs (
  name TEXT PRIMARY KEY,
  interval_s INTEGER NOT NULL,
  last_start INTEGER, last_end INTEGER,
  last_exit INTEGER, last_note TEXT DEFAULT '',
  fails INTEGER DEFAULT 0,        -- consecutive failed runs
  runs INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS discover_feedback (   -- the owner's own clicks in the Discover tab: what triage.py learns from
  id INTEGER, ts INTEGER, action TEXT, kind TEXT, name TEXT, blurb TEXT, score INTEGER
);
CREATE TABLE IF NOT EXISTS triage_decisions (   -- what triage.py decided, so the owner overriding it can be told apart from plain clicks
  id INTEGER, ts INTEGER, decision TEXT, why TEXT
);
CREATE TABLE IF NOT EXISTS discover_rules (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,             -- source | any
  below INTEGER NOT NULL          -- auto-dismiss new finds of this kind scoring under this
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS articles (   -- notes.py: reading-mode copies of story pages
  item_id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, blocks TEXT NOT NULL, words INTEGER DEFAULT 0, author TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS notes (      -- notes.py: highlights (block>=0, anchored by UTF-16 offsets) and story notes (block=-1)
  id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL, block INTEGER NOT NULL DEFAULT -1, start INTEGER DEFAULT 0, end INTEGER DEFAULT 0,
  quote TEXT DEFAULT '', color TEXT DEFAULT 'yellow', note TEXT DEFAULT '', ts INTEGER NOT NULL, upd INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS notes_item ON notes(item_id, block, start);
"""


_ready = False
_req = threading.local()   # connections opened while a web request is being served (see request_begin/request_end)


def request_begin():
    _req.cons = []


def request_end():
    """Roll back and close every connection the finished web request opened, so a handler that failed before commit() or never
    closed its connection cannot keep holding the write lock (which made later requests fail with 'database is locked')."""
    for c in getattr(_req, "cons", None) or []:
        try:
            c.rollback()
            c.close()
        except Exception:
            pass
    _req.cons = None


LOCK_LOG = ROOT / "lock-events.log"


def lock_event(source):
    """Append one dated line when something had to wait or gave up on the database lock (never raises). lock_events() summarises them for the Self tab."""
    try:
        with open(LOCK_LOG, "a") as f:
            f.write(f"{int(__import__('time').time())}\t{source}\n")
    except OSError:
        pass


def lock_events(days=7, now=None, path=None):
    """{"total": n, "by_day": {YYYY-MM-DD: n}, "by_source": {source: n}} for the last `days` days."""
    import time
    now = now or time.time()
    since = now - days * 86400
    out = {"total": 0, "by_day": {}, "by_source": {}}
    try:
        lines = (path or LOCK_LOG).read_text().splitlines()
    except OSError:
        return out
    for l in lines[-5000:]:
        try:
            ts, src = l.split("\t", 1)
            ts = int(ts)
        except ValueError:
            continue
        if ts >= since:
            d = time.strftime("%Y-%m-%d", time.localtime(ts))
            out["total"] += 1
            out["by_day"][d] = out["by_day"].get(d, 0) + 1
            out["by_source"][src] = out["by_source"].get(src, 0) + 1
    return out


def connect():
    """Open the database. Schema setup and migrations run once per process (not on every connection), and the file is in WAL mode
    so the web server and cron jobs can read and write at the same time without 'database is locked' stalls."""
    global _ready
    wait = int(os.environ.get("HAMAI_DB_WAIT") or 30)   # seconds to wait for a write lock; jobrun.py gives cron jobs longer than the web app
    c = sqlite3.connect(DB, timeout=wait)
    c.row_factory = sqlite3.Row
    c.execute(f"PRAGMA busy_timeout={wait * 1000}")
    if not _ready:
        c.execute("PRAGMA journal_mode=WAL")   # persistent: stays on for every later connection
        _init(c)
        _ready = True
    c.execute("PRAGMA synchronous=NORMAL")     # per connection; safe with WAL and far fewer SD-card syncs
    if getattr(_req, "cons", None) is not None:
        _req.cons.append(c)
    return c


def _init(c):
    c.executescript(SCHEMA)
    cols = {r["name"] for r in c.execute("PRAGMA table_info(items)")}
    if "saved" not in cols:
        c.execute("ALTER TABLE items ADD COLUMN saved INTEGER DEFAULT 0")
    for col, ddl in (("group_id", "INTEGER"), ("explain", "TEXT"), ("read", "INTEGER DEFAULT 0")):
        if col not in cols:
            c.execute(f"ALTER TABLE items ADD COLUMN {col} {ddl}")
    scols = {r["name"] for r in c.execute("PRAGMA table_info(sources)")}
    if "fails" not in scols:
        c.execute("ALTER TABLE sources ADD COLUMN fails INTEGER DEFAULT 0")   # consecutive failed runs
    if "tune" not in scols:
        c.execute("ALTER TABLE sources ADD COLUMN tune TEXT DEFAULT ''")      # '' | 'muted' | 'boost' (set by tune_sources.py)
        c.execute("ALTER TABLE sources ADD COLUMN tune_lock INTEGER DEFAULT 0")   # 1 = user chose; auto-tuning leaves it alone
    if "retired" not in scols:
        c.execute("ALTER TABLE sources ADD COLUMN retired INTEGER DEFAULT 0")   # 1 = no longer fetched (retire.py)
    fts = c.execute("SELECT 1 FROM sqlite_master WHERE name='items_fts'").fetchone()
    if not fts:   # full-text index kept in sync by triggers (external-content FTS5)
        c.executescript("""
CREATE VIRTUAL TABLE items_fts USING fts5(title, summary, snippet, tags, content='items', content_rowid='id');
CREATE TRIGGER items_ai AFTER INSERT ON items BEGIN
  INSERT INTO items_fts(rowid,title,summary,snippet,tags) VALUES (new.id,new.title,new.summary,new.snippet,new.tags);
END;
CREATE TRIGGER items_ad AFTER DELETE ON items BEGIN
  INSERT INTO items_fts(items_fts,rowid,title,summary,snippet,tags) VALUES('delete',old.id,old.title,old.summary,old.snippet,old.tags);
END;
CREATE TRIGGER items_au AFTER UPDATE OF title,summary,snippet,tags ON items BEGIN
  INSERT INTO items_fts(items_fts,rowid,title,summary,snippet,tags) VALUES('delete',old.id,old.title,old.summary,old.snippet,old.tags);
  INSERT INTO items_fts(rowid,title,summary,snippet,tags) VALUES (new.id,new.title,new.summary,new.snippet,new.tags);
END;
INSERT INTO items_fts(items_fts) VALUES('rebuild');
""")
        c.commit()
    if "thread_id" not in cols:
        c.execute("ALTER TABLE items ADD COLUMN thread_id INTEGER")   # shared by stories that follow one developing story
        c.commit()
    for col, ddl, note in (("boost", "REAL DEFAULT 0", "rank.py: coverage / thread adjustment to importance (shown as rating)"),
                           ("fb", "REAL DEFAULT 0", "feedback.py: taste adjustment from thumbs/saves (sorting only)"),
                           ("why", "TEXT DEFAULT ''", "rank.py: plain-English reason for the adjustments"),
                           ("later", "INTEGER DEFAULT 0", "1 = in the read-later queue (emailed once in the evening)"),
                           ("takeaways", "TEXT DEFAULT ''", "learn.ensure_takeaways: bullet summary of a video/podcast episode, from its description"),
                           ("whatsnew", "TEXT DEFAULT ''", "learn.ensure_whatsnew: what this story adds to the earlier coverage in its thread"),
                           ("level", "INTEGER DEFAULT 0", "reading difficulty: 1 newcomer can follow, 2 needs some background, 3 expert; 0 = not rated"),
                           ("status", "TEXT DEFAULT ''", "how solid the story is: official (primary source) | reported | rumor | opinion; '' = not rated"),
                           ("reason", "TEXT DEFAULT ''", "the scorer's one-line reason for the importance score")):
        if col not in cols:
            c.execute(f"ALTER TABLE items ADD COLUMN {col} {ddl}")   # {note}
            c.commit()
    c.executescript("CREATE TABLE IF NOT EXISTS feedback (item_id INTEGER PRIMARY KEY, vote INTEGER NOT NULL, ts INTEGER NOT NULL);")
    if "category" not in [r[1] for r in c.execute("PRAGMA table_info(glossary)")]:
        c.execute("ALTER TABLE glossary ADD COLUMN category TEXT DEFAULT ''")   # topic area, for the Glossary tab's filter
        c.commit()
    c.executescript("CREATE TABLE IF NOT EXISTS dropped (source TEXT NOT NULL, ts INTEGER NOT NULL);   -- enrich.py: stories the scorer removed as not about ham radio (feeds the source tuner)\n"
                    "CREATE INDEX IF NOT EXISTS dropped_source_ts ON dropped(source, ts);")
    if "alerted" not in cols:
        c.execute("ALTER TABLE items ADD COLUMN alerted INTEGER DEFAULT 0")
        c.execute("UPDATE items SET alerted=1")   # existing items never trigger push alerts
        c.commit()
    c.executescript("""
CREATE INDEX IF NOT EXISTS items_enriched ON items(enriched);
CREATE INDEX IF NOT EXISTS items_source_pub ON items(source, published DESC);
CREATE INDEX IF NOT EXISTS items_kind_pub ON items(kind, published DESC);
CREATE INDEX IF NOT EXISTS items_thread ON items(thread_id) WHERE thread_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS items_saved ON items(saved) WHERE saved=1;
CREATE INDEX IF NOT EXISTS items_group ON items(group_id) WHERE group_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS clicks_day ON clicks(day);
CREATE INDEX IF NOT EXISTS scan_log_id ON scan_log(finder, id DESC);
""")
    c.commit()
