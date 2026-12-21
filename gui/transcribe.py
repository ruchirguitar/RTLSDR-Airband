"""
Transcription of merged net sessions with faster-whisper.

Works from a session's timing sidecar (sessions.py): each transmission is
transcribed on its own, so the transcript follows the same turns as the radio
traffic and never runs across a beep. Jobs run one at a time on a background
thread - Whisper on a CPU uses every core, so running two at once would only
make both slower.
"""
import json
import os
import queue
import re
import subprocess
import threading
import time
import uuid

import platform_compat
import sessions

MODEL_CHOICES = ("small", "medium", "large-v3-turbo", "large-v3")
DEFAULT_MODEL = "large-v3-turbo"
DEFAULT_LANGUAGES = ["en", "gu", "hi"]
TASKS = ("transcribe", "translate")
# Applied only to the copy of the audio given to Whisper, never to recordings.
DENOISE_FILTERS = {
    "off": None,
    "light": "afftdn=nr=12:nf=-25",
    "strong": "afftdn=nr=24:nf=-20",
}
LANGUAGE_CODE_RE = re.compile(r"^[a-z]{2,3}$")


def whisper_available():
    try:
        import faster_whisper  # noqa: F401
        return True
    except ImportError:
        return False


def model_downloaded(name):
    try:
        from faster_whisper.utils import download_model
        download_model(name, local_files_only=True)
        return True
    except Exception:
        return False


def pick_language(all_language_probs, allowed):
    """Most probable language among the allowed ones. Left unrestricted,
    Whisper often labels Gujarati as Marathi or Bengali."""
    candidates = [p for p in all_language_probs if p[0] in allowed]
    return max(candidates or all_language_probs, key=lambda p: p[1])[0]


def output_names(session_rel, task, denoise):
    kind = "translation" if task == "translate" else "transcript"
    stem = os.path.splitext(session_rel)[0]
    return f"{stem}.{kind}.{denoise}.txt", f"{stem}.{kind}.{denoise}.json"


def available_transcripts(base_dir, session_rel):
    """[{"task", "denoise", "txt", "json"}] for every transcript already
    written for this session."""
    stem = os.path.splitext(session_rel)[0]
    directory = os.path.join(base_dir, os.path.dirname(stem))
    prefix = os.path.basename(stem) + "."
    found = []
    if not os.path.isdir(directory):
        return found
    for name in sorted(os.listdir(directory)):
        match = re.fullmatch(re.escape(prefix) + r"(transcript|translation)\.(\w+)\.json", name)
        if match and match.group(2) in DENOISE_FILTERS:
            json_rel = "/".join(p for p in (os.path.dirname(stem), name) if p)
            found.append({
                "task": "translate" if match.group(1) == "translation" else "transcribe",
                "denoise": match.group(2),
                "json": json_rel,
                "txt": json_rel[:-len(".json")] + ".txt",
            })
    return found


def decode_for_whisper(path, denoise):
    import numpy as np
    cmd = [sessions.ffmpeg_exe(), "-v", "error", "-nostdin", "-i", path]
    if DENOISE_FILTERS[denoise]:
        cmd += ["-af", DENOISE_FILTERS[denoise]]
    cmd += ["-f", "s16le", "-ac", "1", "-ar", str(sessions.SAMPLE_RATE), "-"]
    result = subprocess.run(cmd, capture_output=True, **platform_compat.no_window())
    if result.returncode != 0:
        raise RuntimeError(f"Could not decode {os.path.basename(path)}: {result.stderr.decode(errors='replace').strip()}")
    return np.frombuffer(result.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def format_line(transmission):
    clock = transmission["original_timestamp"].split("_")[1]
    text = transmission["text"] or "(nothing recognized)"
    return f"[{clock[0:2]}:{clock[2:4]}:{clock[4:6]}] ({transmission['language'] or '-'}) {text}"


def transcribe_session(model, base_dir, session_rel, task, denoise, languages, progress=lambda done, total: None):
    """Transcribes every transmission of a merged session and writes the .txt
    and .json outputs. Returns (txt_rel, json_rel, stats) where stats has the
    speech length and wall-clock time, so real speed shows on the user's own
    hardware."""
    started = time.time()
    session_path = os.path.join(base_dir, session_rel)
    with open(os.path.splitext(session_path)[0] + ".json", encoding="utf-8") as f:
        sidecar = json.load(f)
    audio = decode_for_whisper(session_path, denoise)
    rate = sessions.SAMPLE_RATE
    total = len(sidecar["transmissions"])
    results = []
    for done, tx in enumerate(sidecar["transmissions"]):
        progress(done, total)
        start = int(tx["offset_seconds"] * rate)
        clip = audio[start:start + int(tx["duration_seconds"] * rate)]
        if len(clip) < rate // 10:  # under 0.1 s - nothing to hear, and too short to detect a language
            language, segments = None, []
        else:
            _, _, all_probs = model.detect_language(clip)
            language = pick_language(all_probs, languages)
            segments, _ = model.transcribe(
                clip, language=language, task=task, beam_size=5,
                vad_filter=True, condition_on_previous_text=False,
            )
        results.append({
            "index": tx["index"],
            "original_timestamp": tx["original_timestamp"],
            "offset_seconds": tx["offset_seconds"],
            "duration_seconds": tx["duration_seconds"],
            "language": language,
            "text": " ".join(s.text.strip() for s in segments).strip(),
        })
    progress(total, total)
    stats = {
        "speech_seconds": round(sum(tx["duration_seconds"] for tx in sidecar["transmissions"]), 1),
        "elapsed_seconds": round(time.time() - started, 1),
    }

    txt_rel, json_rel = output_names(session_rel, task, denoise)
    with open(os.path.join(base_dir, txt_rel) + ".tmp", "w", encoding="utf-8") as f:
        f.write("\n".join(format_line(r) for r in results) + "\n")
    platform_compat.replace(os.path.join(base_dir, txt_rel) + ".tmp", os.path.join(base_dir, txt_rel))
    with open(os.path.join(base_dir, json_rel) + ".tmp", "w", encoding="utf-8") as f:
        json.dump({
            "session_file": os.path.basename(session_rel),
            "task": task,
            "denoise": denoise,
            "languages_allowed": list(languages),
            "timestamp_basis": sidecar.get("timestamp_basis"),
            **stats,
            "transmissions": results,
        }, f, ensure_ascii=False, indent=2)
    platform_compat.replace(os.path.join(base_dir, json_rel) + ".tmp", os.path.join(base_dir, json_rel))
    return txt_rel, json_rel, stats


# Approximate download sizes, only for showing progress against.
MODEL_DOWNLOAD_BYTES = {"tiny": 75e6, "small": 484e6, "medium": 1.53e9, "large-v3-turbo": 1.62e9, "large-v3": 3.09e9}


def model_cache_bytes(name):
    """Bytes of this model in the Hugging Face cache so far, partial files
    included; None if the cache layout can't be found."""
    try:
        from faster_whisper.utils import _MODELS
        from huggingface_hub.constants import HF_HUB_CACHE
        repo = _MODELS.get(name, name)
        blobs = os.path.join(HF_HUB_CACHE, "models--" + repo.replace("/", "--"), "blobs")
        return sum(entry.stat().st_size for entry in os.scandir(blobs)) if os.path.isdir(blobs) else 0
    except Exception:
        return None


def describe_speed(stats):
    speech, elapsed = stats["speech_seconds"], stats["elapsed_seconds"]
    if elapsed <= 0:
        return "Done"
    return f"Done - {speech:.0f}s of speech in {elapsed:.0f}s ({speech / elapsed:.1f}x real time)"


def load_whisper_model(name):
    from faster_whisper import WhisperModel
    return WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4)


class TranscriptionJobs:
    def __init__(self, model_loader=load_whisper_model, is_downloaded=model_downloaded, downloaded_bytes=model_cache_bytes):
        self._model_loader = model_loader
        self._is_downloaded = is_downloaded
        self._downloaded_bytes = downloaded_bytes
        self._model = None
        self._model_name = None
        self._queue = queue.Queue()
        self._jobs = {}
        self._lock = threading.Lock()
        self._worker = None

    def submit(self, base_dir, session_rel, task, denoise, languages, model_name):
        with self._lock:
            for job in self._jobs.values():
                same = (job["session"], job["task"], job["denoise"], job["model"], job["languages"]) == (
                    session_rel, task, denoise, model_name, list(languages))
                if job["status"] in ("queued", "running") and same:
                    return self._public(job)
            job = {
                "id": uuid.uuid4().hex[:12],
                "session": session_rel,
                "task": task,
                "denoise": denoise,
                "languages": list(languages),
                "model": model_name,
                "status": "queued",
                "message": "Waiting for earlier jobs",
                "done": 0,
                "total": 0,
                "created": time.time(),
                "outputs": None,
                "base_dir": base_dir,
            }
            self._jobs[job["id"]] = job
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run, daemon=True)
                self._worker.start()
        self._queue.put(job["id"])
        return self._public(job)

    def list(self):
        with self._lock:
            return [self._public(j) for j in sorted(self._jobs.values(), key=lambda j: j["created"])]

    def _public(self, job):
        return {k: v for k, v in job.items() if k != "base_dir"}

    def _update(self, job, **fields):
        with self._lock:
            job.update(fields)

    def _run(self):
        while True:
            job = self._jobs[self._queue.get()]
            try:
                if self._model is None or self._model_name != job["model"]:
                    self._model = None
                    if self._is_downloaded(job["model"]):
                        self._update(job, status="running", message=f"Loading the {job['model']} speech model")
                        self._model = self._model_loader(job["model"])
                    else:
                        self._model = self._load_with_download_progress(job)
                    self._model_name = job["model"]
                self._update(job, status="running", message="Transcribing")

                def progress(done, total):
                    self._update(job, done=done, total=total, message=f"Transcribing transmission {min(done + 1, total)} of {total}")

                txt_rel, json_rel, stats = transcribe_session(
                    self._model, job["base_dir"], job["session"], job["task"], job["denoise"], job["languages"], progress)
                self._update(job, status="done", message=describe_speed(stats), outputs={"txt": txt_rel, "json": json_rel}, stats=stats)
            except Exception as e:  # a failed job must not kill the worker for the jobs behind it
                self._update(job, status="error", message=str(e))

    def _load_with_download_progress(self, job):
        """Loads (and so downloads) the model while a side thread reports how
        much has arrived - a first download can take a long time on a slow
        connection, and a frozen-looking status would be worse than a slow one."""
        name = job["model"]
        expected = MODEL_DOWNLOAD_BYTES.get(name)
        stop = threading.Event()

        def report():
            while not stop.wait(2):
                have = self._downloaded_bytes(name)
                if have is None:
                    continue
                of = f" of ~{expected / 1e9:.1f} GB" if expected else ""
                self._update(job, message=f"Downloading the {name} speech model (first time only): {have / 1e6:.0f} MB{of}")

        self._update(job, status="running", message=f"Downloading the {name} speech model (first time only)")
        watcher = threading.Thread(target=report, daemon=True)
        watcher.start()
        try:
            return self._model_loader(name)
        finally:
            stop.set()
            watcher.join()
