import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import maintainer

LOG = '''noise line
Traceback (most recent call last):
  File "/proj/jobrun.py", line 28, in <module>
    con.execute("x")
  File "/usr/lib/python3/sqlite3.py", line 1, in execute
    raise
sqlite3.OperationalError: database is locked
more noise
Traceback (most recent call last):
  File "/proj/status.py", line 65, in poll
    fetch()
requests.exceptions.ConnectionError: boom
'''


class Parse(unittest.TestCase):
    def test_tracebacks_and_project_frame(self):
        tb = maintainer.tracebacks(LOG)
        self.assertEqual([t[0] for t in tb], ["sqlite3.OperationalError: database is locked", "requests.exceptions.ConnectionError: boom"])
        self.assertEqual(tb[0][1], [("/proj/jobrun.py", 28), ("/usr/lib/python3/sqlite3.py", 1)])
        self.assertEqual(maintainer.project_file(tb[0][1], root="/proj"), ("jobrun.py", 28))        # skips the stdlib frame
        self.assertIsNone(maintainer.project_file([("/usr/lib/x.py", 3)], root="/proj"))
        self.assertIsNone(maintainer.project_file([("/proj/tests/test_x.py", 3)], root="/proj"))     # never 'fix' a test to make a failure go away


class Evidence(unittest.TestCase):
    def test_groups_by_file_most_frequent_first_and_ignores_old_logs(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        (root / "a.py").write_text("x = 1\n")
        log = root / "hamai-a.log"
        err = 'Traceback (most recent call last):\n  File "%s", line %d, in f\n    pass\nValueError: bad\n'
        log.write_text(err % (root / "a.py", 3) + err % (root / "a.py", 7))
        old = root / "hamai-old.log"
        old.write_text(err % (root / "a.py", 1))
        os.utime(old, (1, 1))
        ev = maintainer.evidence(now=time.time(), logs=[log, old, root / "missing.log"], root=root)
        self.assertEqual([(e["file"], e["line"], e["count"]) for e in ev], [("a.py", 7, 2)])       # latest line number, old log ignored


class Guard(unittest.TestCase):
    def diff(self, path, n=1):
        return f"--- a/{path}\n+++ b/{path}\n@@ -1,1 +1,{n} @@\n" + "".join(f"+x{i}\n" for i in range(n))

    def test_allowed_and_forbidden_paths(self):
        self.assertTrue(maintainer.allowed_paths(self.diff("status.py"))[0])
        self.assertTrue(maintainer.allowed_paths(self.diff("tests/test_x.py"))[0])
        for bad in ("config.toml", "api-key.txt", "../evil.py", "mail_helper.py", "static/index.html", "share-secret.py", "password.py"):
            self.assertFalse(maintainer.allowed_paths(self.diff(bad))[0], bad)
        self.assertFalse(maintainer.allowed_paths("nothing")[0])

    def test_size_limit(self):
        self.assertTrue(maintainer.allowed_paths(self.diff("a.py", maintainer.MAX_PATCH_LINES))[0])
        self.assertIn("too large", maintainer.allowed_paths(self.diff("a.py", maintainer.MAX_PATCH_LINES + 1))[1])


def project(files):
    d = tempfile.TemporaryDirectory()
    root = Path(d.name)
    (root / "tests").mkdir()
    for name, text in files.items():
        (root / name).write_text(text)
    return d, root


BUGGY = "def add(a, b):\n    return a - b\n"
TEST = ("import unittest\nimport calc\n\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(calc.add(1, 2), 3)\n\n\n"
        "if __name__ == '__main__':\n    unittest.main()\n")
FIX = "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a + b\n"
BREAK = "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a * 100\n"


class Validate(unittest.TestCase):
    def setUp(self):
        self.d, self.root = project({"calc.py": BUGGY, "tests/test_calc.py": TEST})
        self.addCleanup(self.d.cleanup)

    def test_a_good_fix_passes_on_a_copy_and_the_original_is_untouched(self):
        ok, why, clean = maintainer.validate(self.root, FIX)
        self.assertTrue(ok, why)
        self.assertIn("still failing as before: 1", why)                         # the bug's own test failed before the fix
        self.assertIn("+    return a + b", clean)
        self.assertEqual((self.root / "calc.py").read_text(), BUGGY)

    def test_a_diff_that_does_not_apply_or_breaks_a_passing_test_is_refused(self):
        ok, why, _ = maintainer.validate(self.root, FIX.replace("return a - b", "return nothing like it"))
        self.assertFalse(ok)
        self.assertIn("does not apply", why)
        d2, root2 = project({"calc.py": "def add(a, b):\n    return a + b\n", "tests/test_calc.py": TEST})
        self.addCleanup(d2.cleanup)
        ok, why, _ = maintainer.validate(root2, BREAK.replace("-    return a - b", "-    return a + b"))
        self.assertFalse(ok)
        self.assertIn("breaks tests", why)

    def test_forbidden_paths_never_reach_the_copy_step(self):
        with mock.patch.object(maintainer, "_copy") as cp:
            ok, why, _ = maintainer.validate(self.root, FIX.replace("calc.py", "config.toml"))
        self.assertFalse(ok)
        cp.assert_not_called()


class Run(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.props = Path(d.name) / "proposals"
        p = mock.patch.object(maintainer, "PROPOSALS", self.props)
        p.start()
        self.addCleanup(p.stop)
        self.issue = {"error": "ValueError: bad", "file": "a.py", "line": 3, "block": "tb", "count": 2}
        for t, v in (("evidence", [self.issue]), ("over_budget", False)):
            q = mock.patch.object(maintainer, t, return_value=v)
            q.start()
            self.addCleanup(q.stop)

    def test_dry_run_only_reports(self):
        self.assertEqual(maintainer.run(dry=True)[0].split()[0], "a.py:3")
        self.assertFalse(self.props.exists())

    def test_kept_proposal_is_written_and_nothing_is_applied(self):
        notes = maintainer.run(ask=lambda i, r: "diff", check=lambda r, d: (True, "tests pass", "CLEAN DIFF\n"))
        self.assertEqual(len(notes), 1)
        patch = next(self.props.glob("*.patch"))
        self.assertEqual(patch.read_text(), "CLEAN DIFF\n")
        self.assertIn("git apply", next(self.props.glob("*.md")).read_text())

    def test_rejections_are_logged_with_reasons(self):
        maintainer.run(ask=lambda i, r: None)
        maintainer.run(ask=lambda i, r: "diff", check=lambda r, d: (False, "breaks tests: x", ""))
        maintainer.run(ask=mock.Mock(side_effect=RuntimeError("api down")))
        rows = [json.loads(l) for l in (self.props / "rejected.jsonl").read_text().splitlines()]
        self.assertEqual([r["why"][:15] for r in rows], ["model saw no sa", "breaks tests: x", "RuntimeError: a"])
        self.assertFalse(list(self.props.glob("*.patch")))

    def test_over_budget_skips_the_model(self):
        with mock.patch.object(maintainer, "over_budget", return_value=True):
            ask = mock.Mock()
            self.assertIn("skipped", maintainer.run(ask=ask)[0])
            ask.assert_not_called()

    def test_model_reply_parsing(self):
        for reply, expect_none in (("NONE", True), ("none, external cause", True), ("no diff here", True), ("--- a/x.py\n+++ b/x.py\n@@\n+1\n", False), ("```diff\n--- a/x.py\n+++ b/x.py\n@@\n+1\n```", False)):
            with mock.patch.object(maintainer.llm, "ask", return_value=(reply, {})), mock.patch.object(maintainer, "code_around", return_value=("1: x", 1, 1)):
                self.assertEqual(maintainer.ask_fix(self.issue) is None, expect_none, reply[:20])


if __name__ == "__main__":
    unittest.main()


class PatchRules(unittest.TestCase):
    def d(self, path="app.py", plus="    return 2", minus="    return 1", extra=""):
        return f"--- a/{path}\n+++ b/{path}\n@@ -1,3 +1,3 @@\n def f():\n-{minus}\n+{plus}\n x = 1\n{extra}"

    def test_normal_small_fix_is_allowed(self):
        self.assertEqual(maintainer.allowed_paths(self.d()), (True, ""))

    def test_the_safety_net_and_gate_files_are_protected(self):
        for f in ("maintainer.py", "selftest.py", "share.py", "db.py", "jobrun.py", "llm.py", "notifier.py", "pkg/share.py"):
            ok, why = maintainer.allowed_paths(self.d(path=f))
            self.assertFalse(ok, f)
            self.assertIn("safety checks", why)

    def test_dangerous_additions_are_refused_but_removing_them_is_fine(self):
        for bad in ("    subprocess.run(['x'])", "    os.system('x')", "    eval(x)", "    open('f','w')", "    import requests", "    requests.get(u)", "    __import__('os')"):
            ok, why = maintainer.allowed_paths(self.d(plus=bad))
            self.assertFalse(ok, bad)
        self.assertTrue(maintainer.allowed_paths(self.d(plus="    return 2", minus="    subprocess.run(['x'])"))[0])

    def test_tests_may_be_added_to_but_not_weakened(self):
        self.assertTrue(maintainer.allowed_paths("--- a/tests/test_x.py\n+++ b/tests/test_x.py\n@@ -1,1 +1,2 @@\n x = 1\n+def test_new(): pass\n")[0])
        ok, why = maintainer.allowed_paths("--- a/tests/test_x.py\n+++ b/tests/test_x.py\n@@ -1,2 +1,1 @@\n-assert 1 == 2\n x = 1\n")
        self.assertFalse(ok)
        self.assertIn("tests may only be added", why)

    def test_renames_modes_symlinks_binary_and_too_many_files_are_refused(self):
        for hdr in ("rename from a.py\nrename to b.py\n", "old mode 100644\nnew mode 100755\n", "new file mode 120000\n", "deleted file mode 100644\n", "GIT binary patch\n"):
            self.assertFalse(maintainer.allowed_paths(hdr + self.d())[0], hdr)
        many = "".join(self.d(path=f"m{i}.py") for i in range(4))
        ok, why = maintainer.allowed_paths(many)
        self.assertFalse(ok)
        self.assertIn("limit", why)

    def test_file_names_in_a_diff_must_agree(self):
        sneaky = "diff --git a/config.py b/ok.py\n--- a/ok.py\n+++ b/ok.py\n@@ -1 +1 @@\n-a\n+b\n"
        self.assertFalse(maintainer.allowed_paths(sneaky)[0])
        sneaky2 = "--- a/other.py\n+++ b/ok.py\n@@ -1 +1 @@\n-a\n+b\n"
        self.assertFalse(maintainer.allowed_paths(sneaky2)[0])



class Nightly(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.root = Path(self.d.name)
        (self.root / "proposals").mkdir()

    def test_outside_the_code_failures_are_recognised(self):
        for e in ("smtplib.SMTPAuthenticationError: (535, b'x')", "requests.exceptions.ConnectionError: boom", "sqlite3.OperationalError: database is locked",
                  "HTTPError: 429 Client Error"):
            self.assertTrue(maintainer.is_external({"error": e}), e)
        self.assertFalse(maintainer.is_external({"error": "KeyError: 'title'"}))

    def test_same_failure_is_not_tried_twice_within_two_weeks(self):
        issue = {"file": "a.py", "error": "KeyError: 'title'"}
        now = 2_000_000_000
        self.assertFalse(maintainer.already_tried(issue, self.root, now))
        (self.root / "proposals" / "rejected.jsonl").write_text(json.dumps({"ts": now - 3 * 86400, "file": "a.py", "error": "KeyError: 'title'", "why": "x"}) + "\n")
        self.assertTrue(maintainer.already_tried(issue, self.root, now))
        self.assertFalse(maintainer.already_tried(issue, self.root, now + 20 * 86400))      # old enough to try again
        self.assertFalse(maintainer.already_tried({"file": "b.py", "error": "KeyError: 'title'"}, self.root, now))

    def test_a_log_line_from_a_job_that_now_succeeds_is_history(self):
        import sqlite3
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.execute("CREATE TABLE jobs (name TEXT, last_exit INTEGER, fails INTEGER)")
        con.executemany("INSERT INTO jobs VALUES(?,?,?)", [("digest", 0, 0), ("status", 1, 2)])
        self.assertTrue(maintainer.job_healthy({"file": "digest.py"}, con))        # fixed since the log line was written
        self.assertTrue(maintainer.job_healthy({"file": "later_digest.py"}, con) is False)   # no 'later' job row: unknown, keep as evidence
        self.assertFalse(maintainer.job_healthy({"file": "status.py"}, con))       # still failing
        self.assertFalse(maintainer.job_healthy({"file": "app.py"}, con))          # not a scheduled job

    def test_loop_stats(self):
        now = 2_000_000_000
        (self.root / "proposals" / "a.patch").write_text("x")
        os.utime(self.root / "proposals" / "a.patch", (now, now))
        (self.root / "proposals" / "applied.jsonl").write_text(
            json.dumps({"slug": "a", "ts": now - 100, "commit": "c", "auto": True}) + "\n" + json.dumps({"slug": "b", "ts": now - 50, "commit": "d", "rolled_back": now - 10}) + "\n")
        st = maintainer.loop_stats(self.root, now)
        self.assertEqual((st["proposed"], st["applied"], st["rolled_back"], st["auto"], st["keep_rate"]), (1, 2, 1, 1, 0.5))


class AutoApply(unittest.TestCase):
    PATCH_WITH_TEST = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n--- a/tests/test_x.py\n+++ b/tests/test_x.py\n@@ -1 +1,2 @@\n x\n+y\n"
    PATCH_NO_TEST = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n"

    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.root = Path(self.d.name)
        (self.root / "proposals").mkdir()
        self.now = 2_000_000_000
        self.calls = []
        p = mock.patch.object(maintainer, "over_budget", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def put(self, slug, patch):
        (self.root / "proposals" / f"{slug}.patch").write_text(patch)
        (self.root / "proposals" / f"{slug}.md").write_text(f"# {slug}\n")

    def go(self, cfg=None):
        def apply(slug, root=None):
            self.calls.append(slug)
            (self.root / "proposals" / "applied.jsonl").open("a").write(json.dumps({"slug": slug, "ts": self.now, "commit": "abc"}) + "\n")
            return {"status": "applied", "commit": "abc"}
        return maintainer.auto_apply(self.root, self.now, {"maintainer_auto_apply": True} if cfg is None else cfg, apply=apply)

    def test_off_by_default(self):
        self.put("fix-one", self.PATCH_WITH_TEST)
        self.assertEqual(self.go({}), "")
        self.assertEqual(self.calls, [])

    def test_applies_only_a_fix_that_comes_with_a_test(self):
        self.put("fix-no-test", self.PATCH_NO_TEST)
        self.assertEqual(self.go(), "")
        self.assertEqual(self.calls, [])
        self.put("fix-tested", self.PATCH_WITH_TEST)
        self.assertIn("auto-applied fix-tested", self.go())
        self.assertEqual(self.calls, ["fix-tested"])
        rows = maintainer.applied_log(self.root)
        self.assertTrue(rows[0]["auto"])

    def test_cooldown_and_freeze_after_rollback(self):
        self.put("fix-a", self.PATCH_WITH_TEST)
        self.assertIn("auto-applied", self.go())
        self.put("fix-b", self.PATCH_WITH_TEST)
        self.assertIn("waiting", self.go())                 # one per 20 hours
        self.now += 86400
        rows = maintainer.applied_log(self.root)
        rows[0]["rolled_back"] = self.now - 3600
        (self.root / "proposals" / "applied.jsonl").write_text("".join(json.dumps(e) + "\n" for e in rows))
        self.assertIn("frozen", self.go())                  # a rollback in the last 14 days stops self-apply
        self.assertEqual(self.calls, ["fix-a"])


class TestGap(unittest.TestCase):
    NEW = ("--- /dev/null\n+++ b/tests/test_calc.py\n@@ -0,0 +1,12 @@\n+import unittest\n+import calc\n+\n+\n+class T(unittest.TestCase):\n"
           "+    def test_a(self):\n+        self.assertEqual(calc.add(1, 2), 3)\n+\n+    def test_b(self):\n+        self.assertEqual(calc.add(0, 0), 0)\n+\n+    def test_c(self):\n+        self.assertEqual(calc.add(-1, 1), 0)\n")

    def test_tests_only_accepts_a_new_test_file_and_nothing_else(self):
        self.assertEqual(maintainer.tests_only(self.NEW, "calc"), (True, "ok"))
        self.assertFalse(maintainer.tests_only(self.NEW, "other")[0])                                   # never imports the module
        self.assertFalse(maintainer.tests_only(self.NEW.replace("tests/test_calc.py", "calc.py"), "calc")[0])   # touches production code
        self.assertFalse(maintainer.tests_only(self.NEW.replace("--- /dev/null", "--- a/tests/test_calc.py"), "calc")[0])   # edits, not new
        self.assertFalse(maintainer.tests_only(self.NEW.replace("def test_c", "def helper_c"), "calc")[0])  # fewer than 3 tests

    def test_untested_modules_and_weekly_cap(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        (root / "tests").mkdir()
        (root / "proposals").mkdir()
        body = "\n".join(f"def f{i}(x):\n    return x + {i}\n" for i in range(20))
        (root / "covered.py").write_text(body)
        (root / "naked.py").write_text(body)
        (root / "tiny.py").write_text("def a(): pass\n")
        (root / "tests" / "test_covered.py").write_text("import covered\n")
        self.assertEqual([m for m, _ in maintainer.untested_modules(root)], ["naked"])
        issue = maintainer.testgap_issue(root, now=2_000_000_000)
        self.assertEqual(issue["module"], "naked")
        (root / "proposals" / "rejected.jsonl").write_text(json.dumps({"ts": 2_000_000_000 - 5 * 86400, "file": "naked.py", "error": "testgap:naked"}) + "\n")
        self.assertIsNone(maintainer.testgap_issue(root, now=2_000_000_000))                          # tried within 30 days
        for i in range(3):
            (root / "proposals" / f"tests-x{i}.patch").write_text("x")
        os.utime(root / "proposals" / "tests-x0.patch", (2_000_000_000 - 100, 2_000_000_000 - 100))
        self.assertIsNone(maintainer.testgap_issue(root, now=2_000_000_000))                          # weekly cap
