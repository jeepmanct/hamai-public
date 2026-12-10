import sqlite3
import unittest
from unittest import mock

import db
import jobrun


class Retry(unittest.TestCase):
    def setUp(self):
        # retry() logs a lock event per wait; without this the tests wrote fake "jobrun:discover" lines (sys.argv[1] is unittest's
        # "discover") into the real lock-events.log, which the Self tab counts
        p = mock.patch.object(db, "lock_event")
        p.start()
        self.addCleanup(p.stop)

    def test_retries_a_locked_database_then_succeeds(self):
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise sqlite3.OperationalError("database is locked")
        with mock.patch.object(jobrun.time, "sleep") as sl:
            self.assertTrue(jobrun.retry(flaky, tries=5, pause=1))
        self.assertEqual((len(calls), sl.call_count), (3, 2))

    def test_gives_up_quietly_after_the_last_try(self):
        with mock.patch.object(jobrun.time, "sleep"):
            self.assertFalse(jobrun.retry(mock.Mock(side_effect=sqlite3.OperationalError("database is locked")), tries=3, pause=1))

    def test_other_errors_are_not_swallowed(self):
        with self.assertRaises(sqlite3.OperationalError):
            jobrun.retry(mock.Mock(side_effect=sqlite3.OperationalError("no such table: jobs")), tries=3, pause=1)


class Main(unittest.TestCase):
    def run_main(self, start_ok, end_ok, code=0):
        proc = mock.Mock(returncode=code, stdout="out\n", stderr="")
        with mock.patch.object(jobrun, "record_start", return_value=start_ok), mock.patch.object(jobrun, "record_end", return_value=end_ok) as end, \
                mock.patch.object(jobrun.subprocess, "run", return_value=proc) as run, mock.patch("sys.argv", ["jobrun.py", "j", "60", "x.py"]), \
                mock.patch("sys.stderr"), mock.patch("sys.stdout"):
            with self.assertRaises(SystemExit) as ex:
                jobrun.main()
        return ex.exception.code, run, end

    def test_the_job_runs_even_when_its_start_could_not_be_recorded(self):
        code, run, _ = self.run_main(start_ok=False, end_ok=True)
        self.assertEqual(code, 0)
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs["env"]["HAMAI_DB_WAIT"], str(jobrun.DB_WAIT_SECS))   # the job waits longer for locks than the web app

    def test_the_jobs_own_exit_code_wins_over_bookkeeping_failures(self):
        self.assertEqual(self.run_main(start_ok=True, end_ok=False, code=3)[0], 3)


class DbWait(unittest.TestCase):
    def test_wait_comes_from_the_environment(self):
        with mock.patch.dict("os.environ", {"HAMAI_DB_WAIT": "7"}):
            con = db.connect()
            self.assertEqual(con.execute("PRAGMA busy_timeout").fetchone()[0], 7000)
            con.close()
        with mock.patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("HAMAI_DB_WAIT", None)
            con = db.connect()
            self.assertEqual(con.execute("PRAGMA busy_timeout").fetchone()[0], 30000)
            con.close()


if __name__ == "__main__":
    unittest.main()
