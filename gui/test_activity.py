import math
import os
import tempfile
import unittest
from datetime import datetime

import activity

NOW = datetime(2026, 12, 21, 12, 0, 0)

STATS = """# HELP channel_activity_counter Loops of output_thread with frequency active.
# TYPE channel_activity_counter counter
channel_activity_counter{freq="145.500",label="2m FM calling"}\t1200
channel_activity_counter{freq="145.400"}\t0

# HELP channel_noise_level Raw squelch noise_level.
channel_noise_level{freq="145.500",label="2m FM calling"}\t2.000
channel_noise_level{freq="145.400"}\t2.000

# HELP channel_dbfs_noise_level Squelch noise_level as dBFS.
channel_dbfs_noise_level{freq="145.500",label="2m FM calling"}\t-60.000
channel_dbfs_noise_level{freq="145.400"}\t-60.000

channel_signal_level{freq="145.500",label="2m FM calling"}\t20.000
channel_signal_level{freq="145.400"}\t2.200
channel_dbfs_signal_level{freq="145.500",label="2m FM calling"}\t-40.000
channel_dbfs_signal_level{freq="145.400"}\t-59.172
channel_squelch_level{freq="145.500",label="2m FM calling"}\t6.000
channel_squelch_level{freq="145.400"}\t6.000
channel_squelch_counter{freq="145.500",label="2m FM calling"}\t37
channel_squelch_counter{freq="145.400"}\t0
"""


class LiveLevels(unittest.TestCase):
    def test_parses_levels_and_places_squelch_on_the_dbfs_scale(self):
        levels = {c["freq"]: c for c in activity.live_levels(STATS)}
        busy, quiet = levels["145.500"], levels["145.400"]
        self.assertEqual(busy["label"], "2m FM calling")
        self.assertEqual((busy["signal_dbfs"], busy["noise_dbfs"]), (-40.0, -60.0))
        # raw 2.0 is -60 dBFS, so raw 6.0 is -60 + 20*log10(3)
        self.assertAlmostEqual(busy["squelch_dbfs"], -60 + 20 * math.log10(3), places=2)
        self.assertTrue(busy["open"])
        self.assertFalse(quiet["open"])
        self.assertEqual((busy["open_count"], quiet["label"]), (37, None))

    def test_empty_or_garbage_gives_no_channels(self):
        self.assertEqual(activity.live_levels(""), [])
        self.assertEqual(activity.live_levels("not prometheus at all\n"), [])

    def test_stats_path_comes_from_the_config(self):
        self.assertEqual(activity.stats_path_from_config('stats_filepath = "/tmp/s.txt";\ndevices: ();'), "/tmp/s.txt")
        self.assertIsNone(activity.stats_path_from_config("devices: ();"))
        self.assertIsNone(activity.stats_path_from_config("this is { not valid"))


class History(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = self.tmp.name

    def clip(self, station, stamp, label="2m_FM_calling"):
        day = stamp[:8]
        folder = os.path.join(self.base, station, day[:4], day[4:6], day[6:8])
        os.makedirs(folder, exist_ok=True)
        open(os.path.join(folder, f"{station}_{label}_{stamp}.mp3"), "w", encoding="utf-8").close()

    def test_counts_per_frequency_day_and_hour(self):
        for stamp in ("20261221_071500", "20261221_071530", "20261221_190000", "20261220_071500", "20261201_071500"):
            self.clip("145.500", stamp)
        self.clip("145.400", "20261219_210000", label="Net")
        sessions_dir = os.path.join(self.base, "145.500", "2026", "12", "21", "sessions")
        os.makedirs(sessions_dir)
        open(os.path.join(sessions_dir, "145.500_2m_FM_calling_20261221_071500_session_2.mp3"), "w", encoding="utf-8").close()

        stations = {s["station"]: s for s in activity.summarize(self.base, days=14, now=NOW)}
        calling = stations["145.500"]
        self.assertEqual(calling["label"], "2m FM calling")
        self.assertEqual(calling["last_heard"], "20261221_190000")
        self.assertEqual((calling["today"], calling["week"]), (3, 4))
        self.assertEqual(len(calling["daily"]), 14)
        self.assertEqual(calling["daily"][-1], {"date": "2026-12-21", "count": 3})
        self.assertEqual(calling["hourly"][7], 3)
        self.assertEqual(calling["hourly"][19], 1)
        self.assertEqual(sum(calling["hourly"]), 4)  # last 7 days only; 1 Dec is outside
        self.assertEqual(stations["145.400"]["label"], "Net")

    def test_quiet_and_missing_folders(self):
        os.makedirs(os.path.join(self.base, "146.000"))
        stations = activity.summarize(self.base, days=14, now=NOW)
        self.assertEqual(stations[0]["last_heard"], None)
        self.assertEqual(stations[0]["week"], 0)
        self.assertEqual(activity.summarize(os.path.join(self.base, "nope"), now=NOW), [])

    def test_flat_folders_without_dated_subfolders_are_counted(self):
        folder = os.path.join(self.base, "145.500")
        os.makedirs(folder)
        open(os.path.join(folder, "145.500_20261221_101010.mp3"), "w", encoding="utf-8").close()
        stations = activity.summarize(self.base, days=14, now=NOW)
        self.assertEqual((stations[0]["today"], stations[0]["label"]), (1, None))


if __name__ == "__main__":
    unittest.main()
