"""Starts/stops/monitors the rtl_airband binary and keeps a rolling log buffer."""
import collections
import os
import signal
import subprocess
import threading
import time

LOG_MAXLEN = 2000


class ProcessManager:
    def __init__(self):
        self._proc = None
        self._reader_thread = None
        # (sequence number, line): the number keeps counting after old lines
        # fall off the end, so a client's cursor stays meaningful.
        self._log = collections.deque(maxlen=LOG_MAXLEN)
        self._seq = 0
        self._lock = threading.Lock()
        self._started_at = None
        self._last_exit_code = None

    def status(self):
        with self._lock:
            running = self._proc is not None and self._proc.poll() is None
            return {
                "running": running,
                "pid": self._proc.pid if running else None,
                "started_at": self._started_at if running else None,
                "last_exit_code": self._last_exit_code,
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
            if self._proc is not None and self._proc.poll() is None:
                raise RuntimeError("Process is already running")
            if not binary_path:
                raise RuntimeError("No binary path configured")
            if not os.path.isfile(config_path):
                raise RuntimeError(f"Config file not found: {config_path}")

            self._log.clear()
            self._last_exit_code = None
            try:
                # -F: stay in the foreground (no waterfall TUI) so this stays our
                # direct child - without it rtl_airband double-forks into a daemon
                # and the process we're watching exits(0) immediately, leaving us
                # tracking a dead PID while the real engine runs on, untracked.
                self._proc = subprocess.Popen(
                    [binary_path, "-F", "-c", config_path],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",  # one odd byte must not kill the log reader
                    bufsize=1,
                )
            except FileNotFoundError as e:
                raise RuntimeError(f"Binary not found or not executable: {binary_path}") from e
            self._started_at = time.time()

            def _reader(proc):
                try:
                    for line in proc.stdout:
                        self._append(line.rstrip("\n"))
                finally:
                    proc.wait()
                    proc.stdout.close()
                    with self._lock:
                        self._last_exit_code = proc.returncode
                        self._append_locked(f"[process exited with code {proc.returncode}]")

            self._reader_thread = threading.Thread(target=_reader, args=(self._proc,), daemon=True)
            self._reader_thread.start()

    def stop(self, timeout=5):
        with self._lock:
            proc, reader = self._proc, self._reader_thread
        if proc is not None and proc.poll() is None:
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
