import os
import tempfile
import textwrap
import time
import unittest

from process_manager import ProcessManager

# Stand-in engines are .py files, which the process manager runs with this
# Python: that works on Windows too, where a script can't be executed directly.
# Like the real engine, they finish cleanly on SIGTERM (Linux/macOS) or when
# their stdin pipe closes (how the GUI stops it on Windows).
FAKE_BINARY = textwrap.dedent("""\
    import os, signal, sys, threading, time
    print("ARGS:" + " ".join(sys.argv[1:]), flush=True)
    def finish(*_):
        print("clean exit", flush=True)
        os._exit(0)  # from any thread, unlike sys.exit
    signal.signal(signal.SIGTERM, finish)
    threading.Thread(target=lambda: (sys.stdin.read(), finish()), daemon=True).start()
    while True:
        time.sleep(0.05)
""")


class ProcessManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.binary_path = os.path.join(self.tmpdir.name, "fake_rtl_airband.py")
        with open(self.binary_path, "w", encoding="utf-8") as f:
            f.write(FAKE_BINARY)
        self.config_path = os.path.join(self.tmpdir.name, "test.conf")
        open(self.config_path, "w", encoding="utf-8").close()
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


class GracefulStop(unittest.TestCase):
    """Stop must let the engine finish the recording it's writing, not kill it."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.binary_path = os.path.join(self.tmpdir.name, "fake_rtl_airband.py")
        with open(self.binary_path, "w", encoding="utf-8") as f:
            f.write(FAKE_BINARY)
        self.config_path = os.path.join(self.tmpdir.name, "test.conf")
        open(self.config_path, "w", encoding="utf-8").close()

    def stop_cleanly(self, mgr):
        self.addCleanup(mgr.stop)
        mgr.start(self.binary_path, self.config_path)
        deadline = time.time() + 5
        while not any(line.startswith("ARGS:") for line in mgr.logs()) and time.time() < deadline:
            time.sleep(0.02)
        mgr.stop(timeout=5)
        self.assertIn("clean exit", mgr.logs())
        self.assertEqual(mgr.status()["last_exit_code"], 0)

    def test_by_closing_stdin(self):
        self.stop_cleanly(ProcessManager(stop_by_closing_stdin=True))

    @unittest.skipIf(os.name == "nt", "no SIGTERM on Windows")
    def test_by_sigterm(self):
        self.stop_cleanly(ProcessManager(stop_by_closing_stdin=False))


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
    import sys
    print("Failed to open rtlsdr device #0.", flush=True)
    sys.exit(1)
""")


class Watchdog(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.config_path = os.path.join(self.tmpdir.name, "test.conf")
        open(self.config_path, "w", encoding="utf-8").close()

    def binary(self, source):
        path = os.path.join(self.tmpdir.name, "engine.py")
        with open(path, "w", encoding="utf-8") as f:
            f.write(source)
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
