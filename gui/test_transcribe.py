import json
import os
import subprocess
import tempfile
import time
import unittest
from types import SimpleNamespace

import sessions
import transcribe


class PickLanguage(unittest.TestCase):
    def test_restricted_to_allowed(self):
        probs = [("mr", 0.6), ("gu", 0.3), ("hi", 0.08), ("en", 0.02)]
        self.assertEqual(transcribe.pick_language(probs, ["en", "gu", "hi"]), "gu")

    def test_falls_back_to_overall_best_when_none_allowed_present(self):
        self.assertEqual(transcribe.pick_language([("fr", 0.9), ("de", 0.1)], ["en", "gu"]), "fr")


class StubModel:
    """Stands in for WhisperModel: reports Marathi as most likely (as Whisper
    often does for Gujarati) and echoes what it was asked to do."""

    def __init__(self):
        self.calls = []

    def detect_language(self, clip):
        return "mr", 0.6, [("mr", 0.6), ("gu", 0.3), ("en", 0.1)]

    def transcribe(self, clip, language, task, **kwargs):
        self.calls.append({"samples": len(clip), "language": language, "task": task, "kwargs": kwargs})
        return [SimpleNamespace(text=f" {task} {language} ")], None


@unittest.skipUnless(sessions.ffmpeg_available(), "ffmpeg not installed")
class TranscribeSession(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        day = os.path.join(self.tmp.name, "145.400", "2026", "12", "21")
        os.makedirs(day)
        for stamp, seconds in (("071500", 2), ("071505", 3)):
            subprocess.run([sessions.ffmpeg_exe(), "-v", "error", "-nostdin", "-f", "lavfi",
                            "-i", f"sine=frequency=500:duration={seconds}:sample_rate=8000",
                            "-ac", "1", "-c:a", "libmp3lame", "-q:a", "6", os.path.join(day, f"145.400_Net_20261221_{stamp}.mp3")], check=True)
        found = sessions.list_sessions(self.tmp.name, "20261221", 60)
        self.session_rel, sidecar_rel, _ = sessions.merge_clips(self.tmp.name, found[0]["clips"])
        with open(os.path.join(self.tmp.name, sidecar_rel), encoding="utf-8") as f:
            self.sidecar = json.load(f)

    def test_one_call_per_transmission_with_exact_slices(self):
        model = StubModel()
        transcribe.transcribe_session(model, self.tmp.name, self.session_rel, "transcribe", "off", ["en", "gu", "hi"])
        self.assertEqual(len(model.calls), 2)
        for call, tx in zip(model.calls, self.sidecar["transmissions"]):
            self.assertAlmostEqual(call["samples"] / sessions.SAMPLE_RATE, tx["duration_seconds"], delta=0.01)
            self.assertEqual(call["language"], "gu")
            self.assertTrue(call["kwargs"]["vad_filter"])

    def test_writes_readable_transcript_and_json(self):
        txt_rel, json_rel, stats = transcribe.transcribe_session(StubModel(), self.tmp.name, self.session_rel, "translate", "light", ["en", "gu"])
        self.assertAlmostEqual(stats["speech_seconds"], 5, delta=0.3)
        self.assertTrue(txt_rel.endswith(".translation.light.txt"))
        with open(os.path.join(self.tmp.name, txt_rel), encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(lines, ["[07:15:00] (gu) translate gu", "[07:15:05] (gu) translate gu"])
        with open(os.path.join(self.tmp.name, json_rel), encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["denoise"], "light")
        self.assertEqual([t["original_timestamp"] for t in data["transmissions"]], ["20261221_071500", "20261221_071505"])

    def test_available_transcripts_lists_each_variant(self):
        for denoise in ("off", "strong"):
            transcribe.transcribe_session(StubModel(), self.tmp.name, self.session_rel, "transcribe", denoise, ["en"])
        found = transcribe.available_transcripts(self.tmp.name, self.session_rel)
        self.assertEqual(sorted(f["denoise"] for f in found), ["off", "strong"])
        self.assertTrue(all(f["task"] == "transcribe" for f in found))

    def test_job_queue_runs_jobs_and_survives_a_failure(self):
        jobs = transcribe.TranscriptionJobs(model_loader=lambda name: StubModel(), is_downloaded=lambda name: True)
        bad = jobs.submit(self.tmp.name, "145.400/missing_session_2.mp3", "transcribe", "off", ["en"], "small")
        good = jobs.submit(self.tmp.name, self.session_rel, "transcribe", "off", ["en"], "small")
        deadline = time.time() + 10
        while time.time() < deadline and any(j["status"] in ("queued", "running") for j in jobs.list()):
            time.sleep(0.05)
        by_id = {j["id"]: j for j in jobs.list()}
        self.assertEqual(by_id[bad["id"]]["status"], "error")
        self.assertEqual(by_id[good["id"]]["status"], "done")
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, by_id[good["id"]]["outputs"]["txt"])))
        self.assertNotIn("base_dir", by_id[good["id"]])

    def test_identical_pending_job_is_not_queued_twice(self):
        jobs = transcribe.TranscriptionJobs(model_loader=lambda name: time.sleep(0.3) or StubModel(), is_downloaded=lambda name: True)
        first = jobs.submit(self.tmp.name, self.session_rel, "transcribe", "off", ["en"], "small")
        second = jobs.submit(self.tmp.name, self.session_rel, "transcribe", "off", ["en"], "small")
        self.assertEqual(first["id"], second["id"])
        self.assertNotIn("base_dir", second)
        third = jobs.submit(self.tmp.name, self.session_rel, "transcribe", "off", ["en", "gu"], "small")
        self.assertNotEqual(first["id"], third["id"])

    def test_a_zero_length_transmission_is_skipped_not_fatal(self):
        sidecar_path = os.path.join(self.tmp.name, os.path.splitext(self.session_rel)[0] + ".json")
        self.sidecar["transmissions"][1]["duration_seconds"] = 0.0
        with open(sidecar_path, "w", encoding="utf-8") as f:
            json.dump(self.sidecar, f)
        model = StubModel()
        txt_rel, _, _ = transcribe.transcribe_session(model, self.tmp.name, self.session_rel, "transcribe", "off", ["en", "gu"])
        self.assertEqual(len(model.calls), 1)
        with open(os.path.join(self.tmp.name, txt_rel), encoding="utf-8") as f:
            self.assertEqual(f.read().splitlines()[1], "[07:15:05] (-) (nothing recognized)")


class DownloadProgressAndSpeed(unittest.TestCase):
    def test_describe_speed(self):
        self.assertEqual(transcribe.describe_speed({"speech_seconds": 120, "elapsed_seconds": 40}),
                         "Done - 120s of speech in 40s (3.0x real time)")

    def test_first_download_reports_bytes_received(self):
        received = iter(range(100_000_000, 2_000_000_000, 100_000_000))
        seen = []
        jobs = transcribe.TranscriptionJobs(
            model_loader=lambda name: time.sleep(2.5) or StubModel(),
            is_downloaded=lambda name: False,
            downloaded_bytes=lambda name: next(received),
        )
        job = {"id": "x", "model": "large-v3-turbo", "message": ""}
        original_update = jobs._update
        jobs._update = lambda j, **f: (seen.append(f.get("message")), original_update(j, **f))
        jobs._load_with_download_progress(job)
        self.assertTrue(any(m and "MB of ~1.6 GB" in m for m in seen), seen)


if __name__ == "__main__":
    unittest.main()
