import json
import os
import tempfile
import unittest
from unittest import mock

import config_io
# Never let a test read or write the real state.json - set before app is imported.
os.environ["FREQUENCY_RECORDER_STATE"] = os.path.join(tempfile.mkdtemp(prefix="fr-test-"), "state.json")

import app as app_module
from app import safe_recordings_subpath


class ConfigIoRoundTrip(unittest.TestCase):
    def test_modulation_string_round_trips(self):
        text = (
            'devices: ( { type = "rtlsdr"; centerfreq = 145.3; channels: '
            '( { freq = 145.4; modulation = "nfm"; outputs: ( { type = "file"; '
            'directory = "/tmp/x"; filename_template = "a"; } ); } ); } );'
        )
        data = config_io.parse_text(text)
        channel = data["devices"][0]["channels"][0]
        self.assertEqual(channel["modulation"]["value"], "nfm")

        # simulate the browser flipping modulation to "am" and saving back
        channel["modulation"]["value"] = "am"
        out_text = config_io.dump_text(data)
        reparsed = config_io.parse_text(out_text)
        self.assertEqual(reparsed["devices"][0]["channels"][0]["modulation"]["value"], "am")

    def test_whole_number_float_keeps_decimal(self):
        data = config_io.parse_text('x = { freq = 145.0; };')
        self.assertEqual(data["x"]["freq"]["type"], "float")
        out_text = config_io.dump_text(data)
        self.assertIn("145.0", out_text)

    def test_boolean_dumps_lowercase_not_python_style(self):
        # Regression test: the underlying libconf library writes Python's
        # str(bool) ("True"/"False") by default, which real libconfig++
        # rejects as a syntax error - only lowercase true/false parse there.
        # Our own reader is case-insensitive, so this bug is invisible to a
        # pure round-trip through this module and only breaks the real engine.
        data = config_io.parse_text('x = { a = true; b = false; };')
        out_text = config_io.dump_text(data)
        self.assertIn("a = true;", out_text)
        self.assertIn("b = false;", out_text)
        self.assertNotIn("True", out_text)
        self.assertNotIn("False", out_text)

    def test_boolean_dump_does_not_corrupt_string_value(self):
        # A *string* that happens to read "True" must stay a quoted string,
        # not get swept up by the boolean-casing fix.
        data = config_io.parse_text('x = "True";')
        out_text = config_io.dump_text(data)
        self.assertIn('x = "True";', out_text)


class RecordingsPathSafety(unittest.TestCase):
    def test_normal_relative_path_allowed(self):
        result = safe_recordings_subpath("/base/recordings", "2026/09/30/clip.mp3")
        self.assertEqual(result, os.path.abspath(os.path.join("/base/recordings", "2026", "09", "30", "clip.mp3")))

    def test_traversal_is_rejected(self):
        with self.assertRaises(ValueError):
            safe_recordings_subpath("/base/recordings", "../../../etc/passwd")

    def test_absolute_escape_is_rejected(self):
        with self.assertRaises(ValueError):
            safe_recordings_subpath("/base/recordings", "/etc/passwd")


class RecordingsEndpoints(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.client = app_module.app.test_client()

    def test_delete_removes_existing_file(self):
        clip_path = os.path.join(self.tmpdir.name, "clip.mp3")
        open(clip_path, "w", encoding="utf-8").close()
        with mock.patch("app.load_state", return_value={"recordings_dir": self.tmpdir.name}):
            res = self.client.delete("/api/recordings/clip.mp3")
        self.assertEqual(res.status_code, 200)
        self.assertFalse(os.path.exists(clip_path))

    def test_delete_rejects_traversal(self):
        outside = tempfile.NamedTemporaryFile(delete=False)
        outside.close()
        self.addCleanup(lambda: os.path.exists(outside.name) and os.remove(outside.name))
        with mock.patch("app.load_state", return_value={"recordings_dir": self.tmpdir.name}):
            res = self.client.delete("/api/recordings/../" + os.path.basename(outside.name))
        self.assertEqual(res.status_code, 403)
        self.assertTrue(os.path.exists(outside.name))

    def test_delete_missing_file_is_404(self):
        with mock.patch("app.load_state", return_value={"recordings_dir": self.tmpdir.name}):
            res = self.client.delete("/api/recordings/does-not-exist.mp3")
        self.assertEqual(res.status_code, 404)

    def test_open_folder_success_when_opener_available(self):
        with mock.patch("app.load_state", return_value={"recordings_dir": self.tmpdir.name}), \
             mock.patch("app.folder_opener_command", return_value=["true"]), \
             mock.patch("app.subprocess.Popen") as popen:
            res = self.client.post("/api/recordings/open")
        self.assertEqual(res.status_code, 200)
        popen.assert_called_once_with(["true"])

    def test_open_folder_no_opener_found(self):
        with mock.patch("app.load_state", return_value={"recordings_dir": self.tmpdir.name}), \
             mock.patch("app.folder_opener_command", return_value=None):
            res = self.client.post("/api/recordings/open")
        self.assertEqual(res.status_code, 400)

    def test_open_folder_missing_directory(self):
        with mock.patch("app.load_state", return_value={"recordings_dir": "/no/such/dir-xyz"}):
            res = self.client.post("/api/recordings/open")
        self.assertEqual(res.status_code, 400)


class SessionEndpoints(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.client = app_module.app.test_client()
        patcher = mock.patch("app.load_state", return_value={"recordings_dir": self.tmpdir.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def touch(self, rel):
        path = os.path.join(self.tmpdir.name, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w", encoding="utf-8").close()

    def test_list_rejects_bad_date(self):
        self.assertEqual(self.client.get("/api/sessions?date=yesterday").status_code, 400)

    def test_list_reports_missing_ffmpeg_instead_of_failing(self):
        with mock.patch("sessions.ffmpeg_available", return_value=False):
            res = self.client.get("/api/sessions?date=2026-12-21")
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.get_json()["ffmpeg"])

    def test_merge_needs_two_clips(self):
        self.touch("a_20261221_070000.mp3")
        res = self.client.post("/api/sessions/merge", json={"clips": ["a_20261221_070000.mp3"]})
        self.assertEqual(res.status_code, 400)

    def test_merge_rejects_traversal(self):
        self.touch("a_20261221_070000.mp3")
        res = self.client.post("/api/sessions/merge", json={"clips": ["a_20261221_070000.mp3", "../../etc/passwd"]})
        self.assertEqual(res.status_code, 403)

    def test_merge_rejects_a_previous_session_as_input(self):
        self.touch("a_20261221_070000.mp3")
        self.touch("sessions/a_20261221_070000_session_2.mp3")
        res = self.client.post("/api/sessions/merge", json={"clips": ["a_20261221_070000.mp3", "sessions/a_20261221_070000_session_2.mp3"]})
        self.assertEqual(res.status_code, 400)

    def test_merge_rejects_non_audio(self):
        self.touch("a_20261221_070000.mp3")
        self.touch("notes_20261221_070100.txt")
        res = self.client.post("/api/sessions/merge", json={"clips": ["a_20261221_070000.mp3", "notes_20261221_070100.txt"]})
        self.assertEqual(res.status_code, 400)


class TranscriptionEndpoints(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.client = app_module.app.test_client()
        self.state = {
            "recordings_dir": self.tmpdir.name, "whisper_model": "small", "whisper_languages": ["en", "gu", "hi"],
            "whisper_task": "transcribe", "denoise": "off",
        }
        for target, kwargs in (("app.load_state", {"return_value": self.state}), ("app.save_state", {})):
            patcher = mock.patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def touch(self, rel):
        path = os.path.join(self.tmpdir.name, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w", encoding="utf-8").close()

    def test_settings_reject_unknown_model_task_denoise_and_bad_languages(self):
        for body in ({"whisper_model": "huge"}, {"whisper_task": "summarize"}, {"denoise": "max"},
                     {"whisper_languages": []}, {"whisper_languages": ["Gujarati"]}):
            self.assertEqual(self.client.post("/api/settings", json=body).status_code, 400, body)

    def test_settings_accept_valid_values(self):
        res = self.client.post("/api/settings", json={"whisper_model": "medium", "whisper_task": "translate", "denoise": "light", "whisper_languages": ["gu", "en"]})
        self.assertEqual(res.status_code, 200)
        saved = app_module.settings_store.load(app_module.STATE_PATH)
        self.assertEqual((saved["whisper_model"], saved["whisper_languages"]), ("medium", ["gu", "en"]))

    def test_submit_rejects_traversal(self):
        self.assertEqual(self.client.post("/api/transcription/jobs", json={"session": "../../etc/passwd"}).status_code, 403)

    def test_submit_rejects_a_plain_clip(self):
        self.touch("145.400/a_20261221_070000.mp3")
        res = self.client.post("/api/transcription/jobs", json={"session": "145.400/a_20261221_070000.mp3"})
        self.assertEqual(res.status_code, 400)

    def test_submit_rejects_session_without_timing_sidecar(self):
        self.touch("145.400/sessions/a_20261221_070000_session_2.mp3")
        res = self.client.post("/api/transcription/jobs", json={"session": "145.400/sessions/a_20261221_070000_session_2.mp3"})
        self.assertEqual(res.status_code, 400)

    def test_submit_reports_missing_whisper(self):
        self.touch("145.400/sessions/a_20261221_070000_session_2.mp3")
        self.touch("145.400/sessions/a_20261221_070000_session_2.json")
        with mock.patch("transcribe.whisper_available", return_value=False):
            res = self.client.post("/api/transcription/jobs", json={"session": "145.400/sessions/a_20261221_070000_session_2.mp3"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("pip install", res.get_json()["error"])

    def test_submit_queues_with_saved_settings(self):
        self.touch("145.400/sessions/a_20261221_070000_session_2.mp3")
        self.touch("145.400/sessions/a_20261221_070000_session_2.json")
        fake_jobs = mock.Mock()
        fake_jobs.submit.return_value = {"id": "x", "status": "queued"}
        with mock.patch("app.transcription_jobs", fake_jobs), mock.patch("transcribe.whisper_available", return_value=True):
            res = self.client.post("/api/transcription/jobs", json={"session": "145.400/sessions/a_20261221_070000_session_2.mp3", "denoise": "strong"})
        self.assertEqual(res.status_code, 200)
        fake_jobs.submit.assert_called_once_with(
            self.tmpdir.name, "145.400/sessions/a_20261221_070000_session_2.mp3", "transcribe", "strong", ["en", "gu", "hi"], "small")


if __name__ == "__main__":
    unittest.main()


class HamBandStarterConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.configs = os.path.join(self.tmp.name, "configs")
        os.mkdir(self.configs)
        for name, value in (("CONFIGS_DIR", self.configs), ("STATE_PATH", os.path.join(self.tmp.name, "state.json"))):
            patcher = mock.patch.object(app_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = app_module.app.test_client()

    def channel(self, text):
        device = config_io.parse_text(text)["devices"][0]
        return device, device["channels"][0]

    def test_starter_is_2m_fm_recording_per_frequency_in_local_time(self):
        text = config_io.starter_config_text("/data/recs")
        device, ch = self.channel(text)
        self.assertEqual(ch["modulation"], {"__scalar__": True, "type": "string", "value": "nfm"})
        self.assertEqual(ch["freq"]["type"], "float")
        self.assertTrue(144 <= ch["freq"]["value"] <= 146)
        self.assertLess(abs(ch["freq"]["value"] - device["centerfreq"]["value"]), 1.0)
        out = ch["outputs"][0]
        self.assertEqual(out["type"]["value"], "file")
        self.assertEqual(out["directory"]["value"], "/data/recs/145.500")
        self.assertTrue(out["split_on_transmission"]["value"])
        self.assertTrue(config_io.parse_text(text)["localtime"]["value"])

    def test_fresh_install_opens_the_ham_config(self):
        data = self.client.get("/api/config").get_json()
        self.assertEqual(data["filename"], app_module.STARTER_CONFIG)
        self.assertIsNone(data["error"])
        _, ch = self.channel(data["raw"])
        self.assertEqual(ch["modulation"]["value"], "nfm")

    def test_new_config_starts_from_the_ham_template(self):
        self.assertEqual(self.client.post("/api/configs", json={"filename": "club"}).status_code, 200)
        with open(os.path.join(self.configs, "club.conf"), encoding="utf-8") as f:
            _, ch = self.channel(f.read())
        self.assertEqual(ch["modulation"]["value"], "nfm")


class SearchEndpoint(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(app_module, "load_state", return_value={"recordings_dir": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = app_module.app.test_client()

    def test_bad_date_is_rejected(self):
        self.assertEqual(self.client.get("/api/search?q=x&from=21-12-2026").status_code, 400)

    def test_passes_query_and_dates_through(self):
        with mock.patch.object(app_module.search, "search_transcripts", return_value=[]) as fake:
            data = self.client.get("/api/search?q=VU22PR&from=2026-12-01&to=2026-12-31").get_json()
        fake.assert_called_once_with(self.tmp.name, "VU22PR", date_from="2026-12-01", date_to="2026-12-31")
        self.assertEqual(data, {"hits": [], "limit_reached": False})


class SettingsAndConfigErrors(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in (("STATE_PATH", os.path.join(self.tmp.name, "state.json")), ("CONFIGS_DIR", self.tmp.name)):
            patcher = mock.patch.object(app_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = app_module.app.test_client()

    def test_selecting_a_missing_config_is_404_and_keeps_the_old_one(self):
        before = self.client.get("/api/configs").get_json()["active"]
        self.assertEqual(self.client.post("/api/configs/select", json={"filename": "gone.conf"}).status_code, 404)
        self.assertEqual(self.client.get("/api/configs").get_json()["active"], before)
        self.assertEqual(self.client.get("/api/config").status_code, 200)

    def test_bad_config_name_is_400_not_500(self):
        self.assertEqual(self.client.post("/api/configs/select", json={"filename": "../x.conf"}).status_code, 400)

    def test_bad_gap_is_refused_and_sessions_keep_working(self):
        self.assertEqual(self.client.post("/api/settings", json={"session_gap_seconds": "x"}).status_code, 400)
        self.assertEqual(self.client.get("/api/settings").get_json()["session_gap_seconds"], 60)

    def test_recordings_folder_is_expanded_and_echoed(self):
        data = self.client.post("/api/settings", json={"recordings_dir": "~/fr-recs"}).get_json()
        self.assertEqual(data["recordings_dir"], os.path.join(os.path.expanduser("~"), "fr-recs"))

    def test_bad_log_cursor_starts_from_the_beginning_instead_of_crashing(self):
        self.assertEqual(self.client.get("/api/process/logs?since=abc").status_code, 200)


class CommentsSurviveStructuredSave(unittest.TestCase):
    ORIGINAL = ('# My club setup\n# keep gain low, strong site nearby\n\ndevices:\n({\n  type = "rtlsdr"; # the old dongle\n'
                '  index = 0; gain = 20; centerfreq = 145.0; correction = 0;\n  channels: ( { freq = 145.5; label = "a # not a comment"; } );\n});\n')

    def test_header_is_kept_and_other_comments_detected(self):
        header, other = config_io.split_comments(self.ORIGINAL)
        self.assertEqual(header, "# My club setup\n# keep gain low, strong site nearby\n\n")
        self.assertTrue(other)
        self.assertFalse(config_io.split_comments('devices: ({ label = "x # y // z"; });\n')[1])

    def test_save_keeps_header_and_backs_up_once(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "club.conf")
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.ORIGINAL)
        for name, value in (("STATE_PATH", os.path.join(tmp.name, "state.json")), ("CONFIGS_DIR", tmp.name)):
            patcher = mock.patch.object(app_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        client = app_module.app.test_client()
        client.post("/api/configs/select", json={"filename": "club.conf"})
        data = client.get("/api/config").get_json()["data"]
        res = client.post("/api/config", json={"data": data}).get_json()
        self.assertEqual(res["comments_backup"], "club.conf.orig")
        with open(path, encoding="utf-8") as f:
            self.assertTrue(f.read().startswith("# My club setup\n# keep gain low"))
        with open(path + ".orig", encoding="utf-8") as f:
            self.assertEqual(f.read(), self.ORIGINAL)
        self.assertIsNone(client.post("/api/config", json={"data": data}).get_json()["comments_backup"])


class StorageEndpoint(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        state_path = os.path.join(self.tmp.name, "state.json")
        app_module.settings_store.save(state_path, dict(app_module.settings_store.load(state_path), recordings_dir=self.tmp.name))
        for name, value in (("STATE_PATH", state_path), ("CONFIGS_DIR", self.tmp.name)):
            patcher = mock.patch.object(app_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = app_module.app.test_client()
        clip = os.path.join(self.tmp.name, "145.500/2020/01/01/145.500_Net_20200101_071500.mp3")
        os.makedirs(os.path.dirname(clip))
        with open(clip, "wb") as f:
            f.write(b"x" * 300)

    def test_preview_shows_what_a_retention_would_delete_without_deleting(self):
        data = self.client.get("/api/storage?days=30").get_json()
        self.assertEqual((data["would_delete"]["files"], data["would_delete"]["bytes"]), (1, 300))
        self.assertGreater(data["disk"]["total_bytes"], 0)
        self.assertEqual(data["retention_days"], 0)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "145.500/2020/01/01/145.500_Net_20200101_071500.mp3")))

    def test_status_reports_disk_space(self):
        self.assertIn("low", self.client.get("/api/process/status").get_json()["disk"])

    def test_auto_restart_setting_reaches_the_process_manager(self):
        self.client.post("/api/settings", json={"auto_restart_engine": False})
        self.assertFalse(app_module.proc_mgr.auto_restart)
        self.client.post("/api/settings", json={"auto_restart_engine": True})
        self.assertTrue(app_module.proc_mgr.auto_restart)


class ActivityEndpoints(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        state_path = os.path.join(self.tmp.name, "state.json")
        app_module.settings_store.save(state_path, dict(app_module.settings_store.load(state_path),
                                                        recordings_dir=self.tmp.name, active_config="live.conf"))
        for name, value in (("STATE_PATH", state_path), ("CONFIGS_DIR", self.tmp.name)):
            patcher = mock.patch.object(app_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = app_module.app.test_client()
        self.stats = os.path.join(self.tmp.name, "stats.txt")

    def write_config(self, with_stats):
        with open(os.path.join(self.tmp.name, "live.conf"), "w", encoding="utf-8") as f:
            f.write((f'stats_filepath = {json.dumps(self.stats)};\n' if with_stats else "") + "devices: ();\n")

    def test_live_reports_not_configured_with_a_suggested_path(self):
        self.write_config(False)
        data = self.client.get("/api/activity/live").get_json()
        self.assertIsNone(data["stats_path"])
        self.assertTrue(data["suggested_path"].endswith("frequency-recorder-stats.txt"))

    def test_live_reads_the_stats_file_named_in_the_config(self):
        self.write_config(True)
        with open(self.stats, "w", encoding="utf-8") as f:
            f.write('channel_signal_level{freq="145.500"}\t5.0\nchannel_squelch_level{freq="145.500"}\t4.0\n')
        data = self.client.get("/api/activity/live").get_json()
        self.assertEqual(data["stats_path"], self.stats)
        self.assertEqual([(c["freq"], c["open"]) for c in data["channels"]], [("145.500", True)])
        self.assertIsNotNone(data["age_seconds"])

    def test_history_endpoint(self):
        os.makedirs(os.path.join(self.tmp.name, "145.500"))
        self.write_config(False)
        data = self.client.get("/api/activity?days=7").get_json()
        self.assertEqual([s["station"] for s in data["stations"]], ["145.500"])
        self.assertEqual(len(data["stations"][0]["daily"]), 7)
