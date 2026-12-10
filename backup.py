#!/usr/bin/env python3
"""Nightly local backup: consistent SQLite copy (gzipped), config, plus saved stories as JSON.
Keeps 14 days in ~/hamai-backups. Same SD card, so it protects against mistakes and corruption, not card loss:
copy that folder elsewhere if you want real disaster recovery.

  backup.py     cron: 03:15 daily
"""
import gzip
import json
import shutil
import sqlite3
import time
from pathlib import Path

import db

OUT = Path.home() / "hamai-backups"
KEEP = 14


def main():
    OUT.mkdir(mode=0o700, exist_ok=True)
    stamp = time.strftime("%Y%m%d")
    tmp = OUT / f"tmp-{stamp}.db"
    src = sqlite3.connect(db.DB)
    dst = sqlite3.connect(tmp)
    src.backup(dst)   # safe while the collector writes
    dst.close()
    src.close()
    with open(tmp, "rb") as f, gzip.open(OUT / f"hamai-{stamp}.db.gz", "wb") as g:
        shutil.copyfileobj(f, g)
    tmp.unlink()
    con = db.connect()
    saved = [dict(r) for r in con.execute("SELECT url,title,source,published,summary,tags FROM items WHERE saved=1")]
    (OUT / f"saved-{stamp}.json").write_text(json.dumps(saved, indent=1))
    for name in ("share-tokens.json", "share-state.json", "share-suggestions.jsonl", "subscribers.json", "share-secret.txt"):   # live state that is not in git or the DB
        if (db.ROOT / name).exists():
            shutil.copy(db.ROOT / name, OUT / f"{name}-{stamp}")
            (OUT / f"{name}-{stamp}").chmod(0o600)
    for pattern in ("hamai-*.db.gz", "saved-*.json", "catalog-*.json", "share-tokens.json-*", "share-state.json-*", "share-suggestions.jsonl-*", "subscribers.json-*", "share-secret.txt-*"):
        for old in sorted(OUT.glob(pattern))[:-KEEP]:
            old.unlink()
    print("backup ok:", OUT)
    offdisk()


OFF_KEEP_DAYS = 30


def offdisk():
    """Copy today's backup files plus the live config to the other disk, so an SD-card failure loses neither.
    Does nothing (and says so) if that disk is not mounted, rather than silently filling the SD card."""
    import os
    cfgd = db.offdisk()
    if not cfgd:
        print("off-disk copy skipped: offdisk_dir is not set in config.toml")
        return
    OFFDISK, mount = cfgd
    if not os.path.ismount(mount):
        print(f"off-disk copy skipped: {mount} is not mounted")
        return
    OFFDISK.mkdir(parents=True, exist_ok=True)
    OFFDISK.chmod(0o700)
    stamp = time.strftime("%Y%m%d")
    n = 0
    for f in OUT.glob(f"*{stamp}*"):
        shutil.copy2(f, OFFDISK / f.name)
        (OFFDISK / f.name).chmod(0o600)
        n += 1
    for name in ("config.toml", "sources.json", "field.json", "start.json"):   # small live files
        if (db.ROOT / name).exists():
            shutil.copy2(db.ROOT / name, OFFDISK / f"{name}-{stamp}")
            (OFFDISK / f"{name}-{stamp}").chmod(0o600)
    cutoff = time.time() - OFF_KEEP_DAYS * 86400
    for f in OFFDISK.iterdir():
        if f.is_file() and f.stat().st_mtime < cutoff:
            f.unlink()
    (OFFDISK / ".last-ok").write_text(str(int(time.time())))
    print(f"off-disk copy ok: {n} files -> {OFFDISK}")


def verify(live_items=None):
    """Prove the newest backup restores: unpack it into a temp file (never over the live database), run SQLite's integrity
    check, and compare its size to the live data. Also checks the off-disk copy is current. Returns [(name, ok, detail)]."""
    import gzip
    import sqlite3
    import tempfile
    out = []
    files = sorted(OUT.glob("hamai-*.db.gz"))
    if not files:
        return [("backup restores", False, "no backups found")]
    newest = files[-1]
    age_h = (time.time() - newest.stat().st_mtime) / 3600
    out.append(("backup is recent", age_h < 36, f"{newest.name}, {age_h:.0f} h old"))
    try:
        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / "restored.db"
            with gzip.open(newest, "rb") as g, open(dst, "wb") as f:
                shutil.copyfileobj(g, f)
            con = sqlite3.connect(f"file:{dst}?mode=ro", uri=True)
            integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
            n = con.execute("SELECT count(*) FROM items").fetchone()[0]
            con.close()
        # compare with what the live database held when the backup was taken (new sources can add hundreds of stories since)
        live = live_items if live_items is not None else db.connect().execute(
            "SELECT count(*) FROM items WHERE fetched<=?", (int(newest.stat().st_mtime),)).fetchone()[0]
        out.append(("backup restores", integrity == "ok" and n >= 0.9 * live, f"integrity {integrity}, {n} stories vs {live} at backup time"))
    except Exception as ex:
        out.append(("backup restores", False, ex))
    cfgd = db.offdisk()
    if cfgd:     # only checked when a second disk is configured (offdisk_dir in config.toml)
        try:
            off_h = (time.time() - int((cfgd[0] / ".last-ok").read_text())) / 3600
            out.append(("off-disk backup is recent", off_h < 36, f"{off_h:.0f} h old"))
        except (OSError, ValueError):
            out.append(("off-disk backup is recent", False, "no off-disk marker (drive unmounted?)"))
    return out


if __name__ == "__main__":
    import sys
    if "--verify" in sys.argv:
        res = verify()
        for name, ok, detail in res:
            print(("ok   " if ok else "FAIL ") + name + ": " + str(detail))
        sys.exit(0 if all(ok for _n, ok, _d in res) else 1)
    main()
