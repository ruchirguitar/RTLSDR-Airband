import os
import tempfile
import unittest
from datetime import datetime

import storage

NOW = datetime(2026, 12, 21, 12, 0, 0)


class Retention(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = self.tmp.name

    def touch(self, rel, size=1000):
        path = os.path.join(self.base, *rel.split("/"))  # native separators, as os.walk returns them
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b"x" * size)
        return path

    def test_only_old_individual_clips_expire(self):
        old = self.touch("145.500/2026/11/01/145.500_Net_20261101_071500.mp3")
        recent = self.touch("145.500/2026/12/20/145.500_Net_20261220_071500.mp3")
        session = self.touch("145.500/2026/11/01/sessions/145.500_Net_20261101_071500_session_4.mp3")
        transcript = self.touch("145.500/2026/11/01/sessions/145.500_Net_20261101_071500_session_4.transcript.off.txt")
        in_progress = self.touch("145.500/2026/11/01/145.500_Net_20261101_080000.mp3.tmp")
        unrelated = self.touch("notes/2026-11-01 club meeting.mp3")
        expired = storage.expired_clips(self.base, 30, now=NOW)
        self.assertEqual([path for path, _ in expired], [old])
        for kept in (recent, session, transcript, in_progress, unrelated):
            self.assertNotIn(kept, [p for p, _ in expired])

    def test_zero_days_keeps_everything(self):
        self.touch("145.500/2020/01/01/145.500_Net_20200101_071500.mp3")
        self.assertEqual(storage.expired_clips(self.base, 0, now=NOW), [])

    def test_delete_removes_files_and_now_empty_day_folders_only(self):
        self.touch("145.500/2026/11/01/145.500_Net_20261101_071500.mp3", size=500)
        self.touch("145.500/2026/11/02/145.500_Net_20261102_071500.mp3", size=700)
        self.touch("145.500/2026/11/02/sessions/x_session_2.mp3")
        result = storage.delete_expired(self.base, 30, now=NOW)
        self.assertEqual(result, {"files": 2, "bytes": 1200})
        self.assertFalse(os.path.exists(os.path.join(self.base, "145.500/2026/11/01")))
        self.assertTrue(os.path.exists(os.path.join(self.base, "145.500/2026/11/02/sessions/x_session_2.mp3")))
        self.assertTrue(os.path.isdir(self.base))

    def test_missing_folder_is_harmless(self):
        missing = os.path.join(self.base, "nope")
        self.assertEqual(storage.expired_clips(missing, 30, now=NOW), [])
        self.assertEqual(storage.delete_expired(missing, 30, now=NOW), {"files": 0, "bytes": 0})


class DiskSpace(unittest.TestCase):
    def test_reports_the_drive_of_a_folder_that_does_not_exist_yet(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = storage.disk_status(os.path.join(tmp, "not", "made", "yet"))
        self.assertGreater(info["total_bytes"], 0)
        self.assertIn("low", info)

    def test_low_threshold(self):
        gb = 1024 ** 3
        self.assertTrue(storage.is_low(free=1 * gb, total=500 * gb))
        self.assertTrue(storage.is_low(free=3 * gb, total=40 * gb))   # under 10%
        self.assertFalse(storage.is_low(free=50 * gb, total=500 * gb))

    def test_recordings_size_counts_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "a"))
            for name, size in (("a/x.mp3", 100), ("y.mp3", 50)):
                with open(os.path.join(tmp, name), "wb") as f:
                    f.write(b"x" * size)
            self.assertEqual(storage.folder_size(tmp), 150)


if __name__ == "__main__":
    unittest.main()
