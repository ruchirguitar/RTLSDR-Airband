"""Starts/stops/monitors the rtl_airband binary, keeps a rolling log buffer,
and restarts the engine if it stops without being asked to.

An unplugged dongle makes the engine log "async read failed" and, with no
receivers left, exit; while it stays unplugged every start fails at once with
"Failed to open rtlsdr device". Restarting with a growing delay covers both,
so a re-plugged dongle is picked up within a minute with nobody at the PC.
"""
import collections
import os
import re
import signal
import subprocess
import threading
import time

import platform_compat

LOG_MAXLEN = 2000
BACKOFF_SECONDS = (5, 10, 30, 60)
STABLE_RUN_SECONDS = 300  # a run this long resets the backoff

_DONGLE = re.compile(r"Failed to open rtlsdr device|RTLSDR device .*not found|async read failed|All receivers failed|No supported devices found", re.I)
_CONFIG = re.compile(r"Configuration error|Error while parsing configuration|Cannot read configuration file", re.I)


def describe_problem(lines):
    """Plain words for the most recent known failure in the engine's output."""
    for line in reversed(lines):
        if _CONFIG.search(line):
            return "The config has an error (see the log). Fix it, then press Start."
        if _DONGLE.search(line):
            return "The SDR dongle wasn't found - is it plugged in? Retrying automatically."
    return None


def _is_config_error(lines):
    return any(_CONFIG.search(line) for line in lines)


class ProcessManager:
    def __init__(self, backoff=BACKOFF_SECONDS, stop_by_closing_stdin=platform_compat.IS_WINDOWS):
        self._proc = None
        # Windows has no SIGTERM (send_signal kills outright, cutting off the
        # recording being written), so there the engine treats its stdin pipe
        # closing as the request to stop and finish its files.
        self._stop_by_closing_stdin = stop_by_closing_stdin
        self._reader_thread = None
        # (sequence number, line): the number keeps counting after old lines
        # fall off the end, so a client's cursor stays meaningful.
        self._log = collections.deque(maxlen=LOG_MAXLEN)
        self._seq = 0
        self._lock = threading.Lock()
        self._started_at = None
        self._last_exit_code = None
        self._backoff = backoff
        self.auto_restart = True
        self._want_running = False
        self._launch = None  # (binary, config) of the last start
        self._run_lines = []  # output of the current run, for describe_problem
        self._restarts = 0
        self._failures_in_a_row = 0
        self._restart_timer = None
        self._restart_at = None
        self._problem = None

    def status(self):
        with self._lock:
            running = self._proc is not None and self._proc.poll() is None
            return {
                "running": running,
                "pid": self._proc.pid if running else None,
                "started_at": self._started_at if running else None,
                "last_exit_code": self._last_exit_code,
                "auto_restart": self.auto_restart,
                "restarts": self._restarts,
                "next_restart_in": max(0, round(self._restart_at - time.time())) if self._restart_at else None,
                "problem": self._problem,
            }

    def _append(self, line):
        with self._lock:
            self._append_locked(line)

    def _append_locked(self, line):
        self._seq += 1
        self._log.append((self._seq, line))

    def logs(self):
        with self._lock:
            return [line for _, line in self._log]

    def logs_since(self, cursor):
        """Lines after the cursor and the cursor to pass next time. A cursor
        from the future (the GUI server restarted) gets everything kept."""
        with self._lock:
            if cursor > self._seq:
                cursor = 0
            return [line for seq, line in self._log if seq > cursor], self._seq

    def start(self, binary_path, config_path):
        with self._lock:
            self._cancel_restart_locked()
            self._restarts = 0
            self._failures_in_a_row = 0
            self._problem = None
            self._log.clear()
            self._launch_locked(binary_path, config_path)

    def _launch_locked(self, binary_path, config_path):
        if self._proc is not None and self._proc.poll() is None:
            raise RuntimeError("Process is already running")
        if not binary_path:
            raise RuntimeError("No binary path configured")
        if not os.path.isfile(config_path):
            raise RuntimeError(f"Config file not found: {config_path}")
        self._last_exit_code = None
        self._run_lines = []
        try:
            proc = subprocess.Popen(
                platform_compat.engine_command(binary_path, config_path),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",  # one odd byte must not kill the log reader
                bufsize=1,
                **platform_compat.no_window(),
            )
        except (FileNotFoundError, PermissionError) as e:
            raise RuntimeError(f"Binary not found or not executable: {binary_path}") from e
        self._proc = proc
        self._want_running = True
        self._launch = (binary_path, config_path)
        self._started_at = time.time()
        self._reader_thread = threading.Thread(target=self._reader, args=(proc,), daemon=True)
        self._reader_thread.start()

    def _reader(self, proc):
        try:
            for line in proc.stdout:
                line = line.rstrip("\n")
                with self._lock:
                    self._append_locked(line)
                    if proc is self._proc:
                        self._run_lines = (self._run_lines + [line])[-50:]
        finally:
            proc.wait()
            proc.stdout.close()
            try:
                proc.stdin.close()
            except OSError:
                pass
            with self._lock:
                self._last_exit_code = proc.returncode
                self._append_locked(f"[process exited with code {proc.returncode}]")
                if proc is self._proc and self._want_running:
                    self._on_unexpected_exit_locked()

    def _on_unexpected_exit_locked(self):
        lines = self._run_lines
        self._problem = describe_problem(lines) or "The engine stopped unexpectedly (see the log)."
        if not self.auto_restart:
            self._want_running = False
            return
        if _is_config_error(lines):
            self._want_running = False  # retrying can't fix the config
            self._append_locked("[not restarting: the config has an error]")
            return
        if time.time() - (self._started_at or 0) >= STABLE_RUN_SECONDS:
            self._failures_in_a_row = 0
        delay = self._backoff[min(self._failures_in_a_row, len(self._backoff) - 1)]
        self._failures_in_a_row += 1
        self._append_locked(f"[engine stopped unexpectedly - restarting in {delay:g} s]")
        self._restart_at = time.time() + delay
        self._restart_timer = threading.Timer(delay, self._auto_restart)
        self._restart_timer.daemon = True
        self._restart_timer.start()

    def _auto_restart(self):
        with self._lock:
            if not self._want_running or self._restart_timer is None:
                return
            self._restart_timer = None
            self._restart_at = None
            self._restarts += 1
            self._append_locked(f"[restart {self._restarts}]")
            try:
                self._launch_locked(*self._launch)
            except RuntimeError as e:
                self._append_locked(f"[restart failed: {e}]")
                self._problem = str(e)
                self._want_running = False

    def _cancel_restart_locked(self):
        if self._restart_timer is not None:
            self._restart_timer.cancel()
        self._restart_timer = None
        self._restart_at = None

    def stop(self, timeout=5):
        with self._lock:
            self._want_running = False
            self._cancel_restart_locked()
            self._problem = None
            proc, reader = self._proc, self._reader_thread
        if proc is not None and proc.poll() is None:
            if self._stop_by_closing_stdin:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            else:
                proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=timeout)
        # Let the reader write its exit line now, not after a restart has
        # cleared the log for the next run.
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=timeout)

    def restart(self, binary_path, config_path):
        self.stop()
        self.start(binary_path, config_path)
