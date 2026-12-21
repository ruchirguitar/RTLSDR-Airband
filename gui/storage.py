"""Disk space and the optional clean-up of old recordings.

Retention deletes only individual clips the engine wrote, judged by the date
in their filename. Merged sessions and transcripts (the sessions/ folders) are
always kept, since they are the condensed record a net leaves behind, and so is
anything without an engine timestamp in its name.
"""
import os
import shutil
import threading
from datetime import datetime, timedelta

import sessions

LOW_FREE_BYTES = 2 * 1024 ** 3
LOW_FREE_FRACTION = 0.10


def is_low(free, total):
    return free < LOW_FREE_BYTES or (total > 0 and free / total < LOW_FREE_FRACTION)


def disk_status(path):
    """Free space on the drive that holds path (or would, once created)."""
    probe = os.path.abspath(path)
    while not os.path.exists(probe) and os.path.dirname(probe) != probe:
        probe = os.path.dirname(probe)
    usage = shutil.disk_usage(probe)
    return {"free_bytes": usage.free, "total_bytes": usage.total, "low": is_low(usage.free, usage.total)}


def folder_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def expired_clips(base_dir, days, now=None):
    """[(path, size)] of engine clips dated more than `days` days ago."""
    if not days or not os.path.isdir(base_dir):
        return []
    cutoff = ((now or datetime.now()) - timedelta(days=days)).strftime("%Y%m%d")
    found = []
    for root, dirs, files in os.walk(base_dir):
        dirs[:] = sorted(d for d in dirs if d != sessions.SESSIONS_DIRNAME)
        for name in sorted(files):
            if os.path.splitext(name)[1].lower() not in sessions.AUDIO_EXTENSIONS:
                continue
            stamp = sessions.clip_timestamp(name)
            if stamp is None or stamp[:8] >= cutoff:
                continue
            path = os.path.join(root, name)
            try:
                found.append((path, os.path.getsize(path)))
            except OSError:
                pass
    return found


def delete_expired(base_dir, days, now=None):
    deleted = {"files": 0, "bytes": 0}
    emptied = set()
    for path, size in expired_clips(base_dir, days, now):
        try:
            os.remove(path)
        except OSError:
            continue
        deleted["files"] += 1
        deleted["bytes"] += size
        emptied.add(os.path.dirname(path))
    base = os.path.abspath(base_dir)
    for folder in sorted(emptied, key=len, reverse=True):
        # Walk up removing day/month/year folders left empty, never the base.
        folder = os.path.abspath(folder)
        while folder != base and folder.startswith(base + os.sep):
            try:
                os.rmdir(folder)  # only succeeds when empty
            except OSError:
                break
            folder = os.path.dirname(folder)
    return deleted


class RetentionWorker:
    """Applies the retention setting once an hour in the background."""

    def __init__(self, get_settings, interval=3600):
        self._get_settings = get_settings
        self._interval = interval
        self._stop = threading.Event()
        self.last_result = None

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def run_once(self):
        settings = self._get_settings()
        days = settings.get("retention_days", 0)
        if days:
            self.last_result = dict(delete_expired(settings["recordings_dir"], days), at=datetime.now().isoformat(timespec="seconds"))
        return self.last_result

    def _loop(self):
        while not self._stop.wait(5 if self.last_result is None else self._interval):
            try:
                self.run_once()
            except Exception:  # a bad hour must not end the clean-up for good
                pass
            if self.last_result is None:
                self.last_result = {"files": 0, "bytes": 0, "at": datetime.now().isoformat(timespec="seconds")}
