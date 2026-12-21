import json
import os
import subprocess
import tempfile
import unittest

import sessions


class ClipTimestamp(unittest.TestCase):
    def test_plain_split_name(self):
        self.assertEqual(sessions.clip_timestamp("145.400_Net_20261221_071503.mp3"), "20261221_071503")

    def test_include_freq_suffix_is_not_mistaken_for_a_timestamp(self):
        self.assertEqual(sessions.clip_timestamp("145.400_Net_20261221_071503_145400000.mp3"), "20261221_071503")

    def test_transmission_start_naming_uses_the_part_start(self):
        # split_include_transmission_start: <template>_<tx start>_<part start>
        self.assertEqual(sessions.clip_timestamp("145.400_Net_20261221_071503_20261221_081503.mp3"), "20261221_081503")

    def test_no_timestamp(self):
        self.assertIsNone(sessions.clip_timestamp("random_recording.mp3"))

    def test_invalid_date_is_rejected(self):
        self.assertIsNone(sessions.clip_timestamp("x_20261399_071503.mp3"))


class GroupIntoSessions(unittest.TestCase):
    def clip(self, start, duration):
        return {"start": start, "duration": duration}

    def test_gap_larger_than_threshold_splits(self):
        groups = sessions.group_into_sessions([self.clip(0, 5), self.clip(10, 5), self.clip(200, 5)], gap_seconds=60)
        self.assertEqual([len(g) for g in groups], [2, 1])

    def test_gap_is_measured_from_the_end_of_a_long_transmission(self):
        # Starts 120s apart, but the first transmission lasts 100s: only 20s of silence.
        groups = sessions.group_into_sessions([self.clip(0, 100), self.clip(120, 5)], gap_seconds=60)
        self.assertEqual(len(groups), 1)

    def test_unsorted_input(self):
        groups = sessions.group_into_sessions([self.clip(30, 5), self.clip(0, 5), self.clip(15, 5)], gap_seconds=60)
        self.assertEqual([c["start"] for c in groups[0]], [0, 15, 30])


class BeepPcm(unittest.TestCase):
    def test_length_and_silent_edges(self):
        pcm = sessions.beep_pcm()
        expected = 2 * (2 * int(sessions.SAMPLE_RATE * sessions.BEEP_PAD_SECONDS) + int(sessions.SAMPLE_RATE * sessions.BEEP_TONE_SECONDS))
        self.assertEqual(len(pcm), expected)
        pad_bytes = 2 * int(sessions.SAMPLE_RATE * sessions.BEEP_PAD_SECONDS)
        self.assertEqual(pcm[:pad_bytes], b"\x00" * pad_bytes)
        self.assertEqual(pcm[-pad_bytes:], b"\x00" * pad_bytes)
        self.assertNotEqual(pcm[pad_bytes:-pad_bytes].count(b"\x00"), len(pcm) - 2 * pad_bytes)


@unittest.skipUnless(sessions.ffmpeg_available(), "ffmpeg not installed")
class MergeEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.day = os.path.join(self.tmp.name, "145.400", "2026", "12", "21")
        os.makedirs(self.day)

    def make_clip(self, name, seconds, freq, day=None):
        folder = os.path.join(self.tmp.name, "145.400", *day.split("/")) if day else self.day
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        subprocess.run(
            [sessions.ffmpeg_exe(), "-v", "error", "-nostdin", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}:sample_rate=8000",
             "-ac", "1", "-c:a", "libmp3lame", "-q:a", "6", path],
            check=True,
        )
        return path

    def test_lists_then_merges_with_beep_and_exact_offsets(self):
        self.make_clip("145.400_Net_20261221_071500.mp3", 2, 440)
        self.make_clip("145.400_Net_20261221_071505.mp3", 3, 660)
        self.make_clip("145.400_Net_20261221_090000.mp3", 1, 550)  # far later: its own session

        found = sessions.list_sessions(self.tmp.name, "20261221", gap_seconds=60)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["clip_count"], 2)
        self.assertFalse(found[0]["merged"])

        output_rel, sidecar_rel, count = sessions.merge_clips(self.tmp.name, found[0]["clips"])
        self.assertEqual(count, 2)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, output_rel)))
        self.assertIn("/sessions/", output_rel)

        with open(os.path.join(self.tmp.name, sidecar_rel), encoding="utf-8") as f:
            sidecar = json.load(f)
        first, second = sidecar["transmissions"]
        self.assertEqual(first["offset_seconds"], 0.0)
        self.assertAlmostEqual(second["offset_seconds"], first["duration_seconds"] + sidecar["beep_seconds"], places=2)

        merged = sessions.pcm_seconds(sessions.decode_pcm(os.path.join(self.tmp.name, output_rel)))
        expected = first["duration_seconds"] + sidecar["beep_seconds"] + second["duration_seconds"]
        self.assertAlmostEqual(merged, expected, delta=0.15)  # MP3 frame padding on re-encode

        self.assertTrue(sessions.list_sessions(self.tmp.name, "20261221", gap_seconds=60)[0]["merged"])

    def test_previous_session_outputs_are_never_inputs(self):
        self.make_clip("145.400_Net_20261221_071500.mp3", 1, 440)
        self.make_clip("145.400_Net_20261221_071505.mp3", 1, 660)
        found = sessions.list_sessions(self.tmp.name, "20261221", gap_seconds=60)
        sessions.merge_clips(self.tmp.name, found[0]["clips"])
        again = sessions.list_sessions(self.tmp.name, "20261221", gap_seconds=60)
        self.assertEqual(again[0]["clip_count"], 2)

    def test_a_net_crossing_midnight_is_one_session_on_the_day_it_started(self):
        self.make_clip("145.400_Net_20261221_235950.mp3", 2, 440)
        self.make_clip("145.400_Net_20261222_000005.mp3", 2, 660, day="2026/12/22")
        self.make_clip("145.400_Net_20261222_000015.mp3", 2, 550, day="2026/12/22")
        self.make_clip("145.400_Net_20261222_090000.mp3", 1, 440, day="2026/12/22")  # next morning
        self.make_clip("145.400_Net_20261222_090005.mp3", 1, 660, day="2026/12/22")

        evening = sessions.list_sessions(self.tmp.name, "20261221", gap_seconds=60)
        self.assertEqual([s["clip_count"] for s in evening], [3])
        self.assertEqual(evening[0]["last_timestamp"], "20261222_000015")
        self.assertTrue(evening[0]["output"].startswith("145.400/2026/12/21/sessions/"))
        output_rel, sidecar_rel, count = sessions.merge_clips(self.tmp.name, evening[0]["clips"])
        self.assertEqual((output_rel, count), (evening[0]["output"], 3))
        with open(os.path.join(self.tmp.name, sidecar_rel), encoding="utf-8") as f:
            stamps = [tx["original_timestamp"] for tx in json.load(f)["transmissions"]]
        self.assertEqual(stamps, ["20261221_235950", "20261222_000005", "20261222_000015"])

        next_day = sessions.list_sessions(self.tmp.name, "20261222", gap_seconds=60)
        self.assertEqual([s["first_timestamp"] for s in next_day], ["20261222_090000"])


if __name__ == "__main__":
    unittest.main()
