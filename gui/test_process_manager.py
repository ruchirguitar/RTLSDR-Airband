import os
import stat
import tempfile
import textwrap
import time
import unittest

from process_manager import ProcessManager

FAKE_BINARY = textwrap.dedent("""\
    #!/usr/bin/env python3
    import sys, time
    print("ARGS:" + " ".join(sys.argv[1:]), flush=True)
    while True:
        time.sleep(0.05)
""")


class ProcessManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.binary_path = os.path.join(self.tmpdir.name, "fake_rtl_airband")
        with open(self.binary_path, "w") as f:
            f.write(FAKE_BINARY)
        os.chmod(self.binary_path, os.stat(self.binary_path).st_mode | stat.S_IEXEC)
        self.config_path = os.path.join(self.tmpdir.name, "test.conf")
        open(self.config_path, "w").close()
        self.mgr = ProcessManager()
        self.addCleanup(self.mgr.stop)

    def _wait_until(self, predicate, timeout=2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        self.fail("condition not met in time")

    def test_start_passes_foreground_flag(self):
        # rtl_airband double-forks into a daemon unless told to stay in the
        # foreground; without -F, the process we spawn would exit(0) right
        # after forking, and we'd be watching a dead PID (see start() comment).
        self.mgr.start(self.binary_path, self.config_path)
        self._wait_until(lambda: self.mgr.status()["running"])
        self._wait_until(lambda: any(line.startswith("ARGS:") for line in self.mgr.logs()))
        args_line = next(line for line in self.mgr.logs() if line.startswith("ARGS:"))
        self.assertIn("-F", args_line[len("ARGS:"):].split())

    def test_stop_ends_the_process(self):
        self.mgr.start(self.binary_path, self.config_path)
        self._wait_until(lambda: self.mgr.status()["running"])
        self.mgr.stop()
        self._wait_until(lambda: not self.mgr.status()["running"])

    def test_restart_does_not_carry_the_old_runs_exit_into_the_new_log(self):
        self.mgr.start(self.binary_path, self.config_path)
        self._wait_until(lambda: self.mgr.status()["running"])
        self.mgr.restart(self.binary_path, self.config_path)
        self._wait_until(lambda: any(line.startswith("ARGS:") for line in self.mgr.logs()))
        time.sleep(0.2)
        self.assertFalse(any("process exited" in line for line in self.mgr.logs()), self.mgr.logs())
        self.assertIsNone(self.mgr.status()["last_exit_code"])


class LogPaging(unittest.TestCase):
    def test_log_keeps_flowing_after_the_buffer_fills(self):
        mgr = ProcessManager()
        for i in range(2500):
            mgr._append(f"line {i}")
        lines, cursor = mgr.logs_since(0)
        self.assertEqual(len(lines), 2000)
        self.assertEqual(lines[-1], "line 2499")
        self.assertEqual(mgr.logs_since(cursor), ([], cursor))
        mgr._append("line 2500")
        self.assertEqual(mgr.logs_since(cursor), (["line 2500"], cursor + 1))

    def test_cursor_from_before_a_gui_restart_gets_everything_kept(self):
        mgr = ProcessManager()
        mgr._append("fresh")
        self.assertEqual(mgr.logs_since(9999), (["fresh"], 1))


CRASHING_BINARY = textwrap.dedent("""\
    #!/usr/bin/env python3
    import sys
    print("Failed to open rtlsdr device #0.", flush=True)
    sys.exit(1)
""")


class Watchdog(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.config_path = os.path.join(self.tmpdir.name, "test.conf")
        open(self.config_path, "w").close()

    def binary(self, source):
        path = os.path.join(self.tmpdir.name, "engine")
        with open(path, "w") as f:
            f.write(source)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        return path

    def wait_until(self, predicate, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        self.fail("condition not met in time")

    def test_an_engine_that_dies_is_restarted_and_the_reason_is_kept(self):
        mgr = ProcessManager(backoff=(0.1, 0.2))
        self.addCleanup(mgr.stop)
        mgr.start(self.binary(CRASHING_BINARY), self.config_path)
        self.wait_until(lambda: mgr.status()["restarts"] >= 2)
        status = mgr.status()
        self.assertEqual(status["problem"], "The SDR dongle wasn't found - is it plugged in? Retrying automatically.")
        self.assertIn("Failed to open rtlsdr device #0.", mgr.logs())
        self.assertTrue(any("restarting in" in line for line in mgr.logs()))

    def test_stop_cancels_a_pending_restart(self):
        mgr = ProcessManager(backoff=(0.3,))
        mgr.start(self.binary(CRASHING_BINARY), self.config_path)
        self.wait_until(lambda: mgr.status()["next_restart_in"] is not None)
        mgr.stop()
        restarts = mgr.status()["restarts"]
        time.sleep(0.6)
        self.assertEqual(mgr.status()["restarts"], restarts)
        self.assertIsNone(mgr.status()["next_restart_in"])
        self.assertIsNone(mgr.status()["problem"])

    def test_no_restart_when_turned_off(self):
        mgr = ProcessManager(backoff=(0.1,))
        mgr.auto_restart = False
        mgr.start(self.binary(CRASHING_BINARY), self.config_path)
        self.wait_until(lambda: mgr.status()["last_exit_code"] == 1)
        time.sleep(0.3)
        self.assertEqual(mgr.status()["restarts"], 0)

    def test_a_deliberate_stop_is_not_restarted(self):
        mgr = ProcessManager(backoff=(0.1,))
        mgr.start(self.binary(FAKE_BINARY), self.config_path)
        self.wait_until(lambda: mgr.status()["running"])
        mgr.stop()
        time.sleep(0.3)
        self.assertFalse(mgr.status()["running"])
        self.assertEqual(mgr.status()["restarts"], 0)


class ProblemDetection(unittest.TestCase):
    def test_known_engine_failures_get_plain_words(self):
        from process_manager import describe_problem
        self.assertIn("dongle", describe_problem(["RTLSDR device #0: async read failed, disabling", "All receivers failed, exiting"]))
        self.assertIn("dongle", describe_problem(["RTLSDR device with serial number 77 not found"]))
        self.assertIn("config", describe_problem(["Error while parsing configuration file line 3: syntax error"]))
        self.assertIsNone(describe_problem(["Starting", "all good"]))


if __name__ == "__main__":
    unittest.main()
