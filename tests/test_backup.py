"""backup.py against a throwaway database and folders: nothing here touches the real DB or ~/hamai-backups.

A backup that silently does not restore is only discovered when it is needed, so these tests check the whole chain:
make a backup, restore it, count what came back, and make sure the checks that watch it (verify) go red when they should.
"""
import gzip
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import backup
import db

NOW = int(time.time())


class BackupCase(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name) / "app"
        self.root.mkdir()
        self.out = Path(self.td.name) / "backups"
        (self.root / "catalog.json").write_text('{"models": []}')
        self._patches = [mock.patch.object(db, "ROOT", self.root), mock.patch.object(db, "DB", self.root / "hamai.db"),
                         mock.patch.object(db, "_ready", False), mock.patch.object(backup, "OUT", self.out)]
        for p in self._patches:
            p.start()
        con = db.connect()
        for i in range(30):
            con.execute("INSERT INTO items(url,title,source,kind,published,fetched,saved,summary,tags) VALUES(?,?,?,?,?,?,?,?,?)",
                        (f"https://e.org/{i}", f"Story {i}", "S", "news", NOW - i, NOW - 100, 1 if i < 3 else 0, "sum", '["x"]'))
        con.commit()
        con.close()
        self.stamp = time.strftime("%Y%m%d")

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self.td.cleanup()

    def run_main(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            backup.main()
        return buf.getvalue()

    def restored(self, gz):
        path = Path(self.td.name) / "restored.db"
        with gzip.open(gz, "rb") as g, open(path, "wb") as f:
            f.write(g.read())
        con = sqlite3.connect(path)
        return con


class MakeBackup(BackupCase):
    def test_backup_restores_with_every_story(self):
        out = self.run_main()
        self.assertIn("backup ok", out)
        con = self.restored(self.out / f"hamai-{self.stamp}.db.gz")
        self.assertEqual(con.execute("SELECT count(*) FROM items").fetchone()[0], 30)
        self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        con.close()

    def test_backup_is_a_snapshot_not_a_reference_to_the_live_file(self):
        self.run_main()
        live = db.connect()
        live.execute("DELETE FROM items")
        live.commit()
        live.close()
        con = self.restored(self.out / f"hamai-{self.stamp}.db.gz")
        self.assertEqual(con.execute("SELECT count(*) FROM items").fetchone()[0], 30)

    def test_saved_stories_export_has_only_saved_ones(self):
        self.run_main()
        saved = json.loads((self.out / f"saved-{self.stamp}.json").read_text())
        self.assertEqual(sorted(s["title"] for s in saved), ["Story 0", "Story 1", "Story 2"])
        self.assertEqual({"url", "title", "source", "published", "summary", "tags"}, set(saved[0]))

    def test_no_temp_file_is_left(self):
        self.run_main()
        self.assertEqual(list(self.out.glob("tmp-*")), [])

    def test_state_files_copied_privately_and_missing_ones_skipped(self):
        (self.root / "share-tokens.json").write_text("{}")
        (self.root / "share-secret.txt").write_text("s3cret")
        self.run_main()
        for name in ("share-tokens.json", "share-secret.txt"):
            f = self.out / f"{name}-{self.stamp}"
            self.assertTrue(f.exists(), name)
            self.assertEqual(f.stat().st_mode & 0o777, 0o600, f"{name} must not be world-readable")
        self.assertFalse((self.out / f"subscribers.json-{self.stamp}").exists())

    def test_backup_folder_is_private(self):
        self.run_main()
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)

    def test_running_twice_in_a_day_overwrites_instead_of_failing(self):
        self.run_main()
        self.run_main()
        self.assertEqual(len(list(self.out.glob("hamai-*.db.gz"))), 1)

    def test_only_the_newest_fourteen_are_kept(self):
        self.out.mkdir(mode=0o700)
        for d in range(1, 17):
            (self.out / f"hamai-2020{d:02d}01.db.gz").write_bytes(b"old")
            (self.out / f"saved-2020{d:02d}01.json").write_text("[]")
        self.run_main()
        kept = sorted(p.name for p in self.out.glob("hamai-*.db.gz"))
        self.assertEqual(len(kept), backup.KEEP)
        self.assertIn(f"hamai-{self.stamp}.db.gz", kept)
        self.assertNotIn("hamai-20200101.db.gz", kept)      # the oldest went first
        self.assertEqual(len(list(self.out.glob("saved-*.json"))), backup.KEEP)


class Verify(BackupCase):
    def checks(self, **kw):
        return {n: (ok, d) for n, ok, d in backup.verify(**kw)}

    def test_fresh_backup_passes(self):
        self.run_main()
        c = self.checks()
        self.assertTrue(c["backup is recent"][0], c)
        self.assertTrue(c["backup restores"][0], c)

    def test_no_backups_is_a_failure(self):
        self.assertEqual([(n, ok) for n, ok, _ in backup.verify()], [("backup restores", False)])

    def test_stale_backup_is_flagged(self):
        self.run_main()
        f = self.out / f"hamai-{self.stamp}.db.gz"
        old = time.time() - 48 * 3600
        os.utime(f, (old, old))
        self.assertFalse(self.checks()["backup is recent"][0])

    def test_corrupt_backup_fails_to_restore(self):
        self.run_main()
        f = self.out / f"hamai-{self.stamp}.db.gz"
        f.write_bytes(b"this is not gzip")
        self.assertFalse(self.checks()["backup restores"][0])

    def test_truncated_database_fails_to_restore(self):
        self.run_main()
        f = self.out / f"hamai-{self.stamp}.db.gz"
        raw = gzip.decompress(f.read_bytes())
        f.write_bytes(gzip.compress(raw[: len(raw) // 3]))
        self.assertFalse(self.checks()["backup restores"][0])

    def test_backup_much_smaller_than_live_data_fails(self):
        self.run_main()
        self.assertFalse(self.checks(live_items=1000)["backup restores"][0])     # 30 of 1000 is not a backup
        self.assertTrue(self.checks(live_items=32)["backup restores"][0])        # a few stories arriving since is fine

    def test_verify_never_writes_over_the_live_database(self):
        self.run_main()
        before = (self.root / "hamai.db").stat().st_mtime_ns
        self.checks()
        self.assertEqual((self.root / "hamai.db").stat().st_mtime_ns, before)


class OffDisk(BackupCase):
    def setUp(self):
        super().setUp()
        self.mount = Path(self.td.name) / "usb"
        self.mount.mkdir()
        self.dest = self.mount / "hamai-offsite"

    def configure(self):
        (self.root / "config.toml").write_text(f'offdisk_dir = "{self.dest}"\noffdisk_mount = "{self.mount}"\n')

    def test_not_configured_is_skipped_quietly(self):
        out = self.run_main()
        self.assertIn("off-disk copy skipped: offdisk_dir is not set", out)
        self.assertFalse(self.dest.exists())

    def test_unmounted_disk_is_not_written_to(self):
        """Writing anyway would fill the SD card with a folder that was meant to be on the other disk."""
        self.configure()
        with mock.patch("os.path.ismount", return_value=False):
            out = self.run_main()
        self.assertIn("is not mounted", out)
        self.assertFalse(self.dest.exists())

    def test_mounted_disk_gets_todays_files_privately(self):
        self.configure()
        with mock.patch("os.path.ismount", return_value=True):
            out = self.run_main()
        self.assertIn("off-disk copy ok", out)
        copied = {p.name for p in self.dest.iterdir()}
        self.assertIn(f"hamai-{self.stamp}.db.gz", copied)
        self.assertIn(f"saved-{self.stamp}.json", copied)
        self.assertIn(f"config.toml-{self.stamp}", copied)
        self.assertIn(".last-ok", copied)
        self.assertEqual((self.dest / f"config.toml-{self.stamp}").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o700)

    def test_old_offdisk_files_are_pruned_but_recent_ones_stay(self):
        self.configure()
        self.dest.mkdir()
        old, fresh = self.dest / "hamai-19990101.db.gz", self.dest / "hamai-20250101.db.gz"
        old.write_bytes(b"x")
        fresh.write_bytes(b"x")
        t = time.time() - (backup.OFF_KEEP_DAYS + 2) * 86400
        os.utime(old, (t, t))
        with mock.patch("os.path.ismount", return_value=True):
            self.run_main()
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())

    def test_verify_checks_the_offdisk_marker(self):
        self.configure()
        with mock.patch("os.path.ismount", return_value=True):
            self.run_main()
        names = {n: ok for n, ok, _ in backup.verify()}
        self.assertTrue(names["off-disk backup is recent"])
        (self.dest / ".last-ok").write_text(str(int(time.time()) - 72 * 3600))
        self.assertFalse({n: ok for n, ok, _ in backup.verify()}["off-disk backup is recent"])
        (self.dest / ".last-ok").unlink()
        self.assertFalse({n: ok for n, ok, _ in backup.verify()}["off-disk backup is recent"])


if __name__ == "__main__":
    unittest.main()
