"""The few things that differ between Windows, Linux and macOS."""
import os
import shutil
import subprocess
import sys
import time

IS_WINDOWS = os.name == "nt"


def replace(src, dst, attempts=20, delay=0.05):
    """os.replace, retried for about a second on PermissionError: on Windows a
    file that antivirus or the search indexer has open for a moment can't be
    replaced."""
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


def no_window():
    """Popen arguments that stop each child process from flashing up its own
    console window when the GUI runs without one on Windows."""
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def engine_command(binary_path, config_path):
    # -F: stay in the foreground, so the engine stays our direct child. Without
    # it rtl_airband double-forks into a daemon on Linux/macOS and the process
    # we watch exits at once while the real engine runs on, untracked.
    args = ["-F", "-c", config_path]
    if binary_path.endswith(".py"):  # a stand-in engine; Windows can't run scripts directly
        return [sys.executable, binary_path] + args
    return [binary_path] + args


def find_engine(binary_path, bundled_dir):
    """The configured engine, or the copy shipped next to the app when the
    setting is a bare name that isn't on PATH (the Windows installer puts it
    there rather than editing PATH)."""
    if os.path.dirname(binary_path) or shutil.which(binary_path):
        return binary_path
    name = binary_path if binary_path.lower().endswith(".exe") or not IS_WINDOWS else binary_path + ".exe"
    bundled = os.path.join(bundled_dir, name)
    return bundled if os.path.isfile(bundled) else binary_path
