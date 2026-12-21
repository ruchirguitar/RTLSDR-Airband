import json
import os
import tempfile
import threading
import unittest

import settings_store


class SettingsStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "state.json")

    def test_missing_file_gives_defaults(self):
        state = settings_store.load(self.path)
        self.assertEqual(state["session_gap_seconds"], 60)
        self.assertEqual(state["whisper_languages"], ["en", "gu", "hi"])

    def test_bad_stored_values_fall_back_to_defaults_instead_of_breaking_pages(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"session_gap_seconds": "x", "live_sample_rate": -5, "recordings_dir": 7,
                       "whisper_model": "huge", "denoise": "max", "password_hash": "keep-me"}, f)
        state = settings_store.load(self.path)
        self.assertEqual(state["session_gap_seconds"], 60)
        self.assertEqual(state["live_sample_rate"], 16000)
        self.assertEqual(state["whisper_model"], "large-v3-turbo")
        self.assertEqual(state["denoise"], "off")
        self.assertTrue(os.path.isabs(state["recordings_dir"]))
        self.assertEqual(state["password_hash"], "keep-me")

    def test_corrupt_file_is_kept_aside_and_defaults_used(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write('{"recordings_dir": "/a"')  # cut off mid-write
        state = settings_store.load(self.path)
        self.assertEqual(state["session_gap_seconds"], 60)
        self.assertTrue(os.path.exists(self.path + ".corrupt"))

    def test_save_is_atomic_and_round_trips(self):
        state = settings_store.load(self.path)
        state["session_gap_seconds"] = 90
        settings_store.save(self.path, state)
        self.assertEqual(settings_store.load(self.path)["session_gap_seconds"], 90)
        self.assertEqual(os.listdir(self.tmp.name), ["state.json"])

    def test_concurrent_updates_are_not_lost(self):
        def bump(key, value):
            settings_store.update(self.path, lambda s: s.__setitem__(key, value))
        threads = [threading.Thread(target=bump, args=("session_gap_seconds", 75)),
                   threading.Thread(target=bump, args=("denoise", "light"))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        state = settings_store.load(self.path)
        self.assertEqual((state["session_gap_seconds"], state["denoise"]), (75, "light"))


class ValidateChanges(unittest.TestCase):
    def test_paths_are_expanded(self):
        changes = settings_store.validate_changes({"recordings_dir": "~/recs/"})
        self.assertEqual(changes["recordings_dir"], os.path.join(os.path.expanduser("~"), "recs"))

    def test_numbers_are_checked(self):
        self.assertEqual(settings_store.validate_changes({"session_gap_seconds": "45"}), {"session_gap_seconds": 45.0})
        for bad in ({"session_gap_seconds": "x"}, {"session_gap_seconds": 0},
                    {"live_sample_rate": 12345}, {"recordings_dir": ""}, {"binary_path": "  "}):
            with self.assertRaises(ValueError, msg=bad):
                settings_store.validate_changes(bad)

    def test_whisper_settings_are_checked(self):
        with self.assertRaises(ValueError):
            settings_store.validate_changes({"whisper_languages": ["en", "Gujarati"]})
        self.assertEqual(settings_store.validate_changes({"whisper_languages": ["en", "gu"]}),
                         {"whisper_languages": ["en", "gu"]})

    def test_reliability_settings(self):
        self.assertEqual(settings_store.validate_changes({"retention_days": "30", "auto_restart_engine": False}),
                         {"retention_days": 30, "auto_restart_engine": False})
        for bad in ({"retention_days": -1}, {"retention_days": "x"}, {"start_engine_on_launch": "yes"}):
            with self.assertRaises(ValueError, msg=bad):
                settings_store.validate_changes(bad)

    def test_unknown_keys_are_ignored(self):
        self.assertEqual(settings_store.validate_changes({"password_hash": "x", "denoise": "light"}), {"denoise": "light"})


if __name__ == "__main__":
    unittest.main()
