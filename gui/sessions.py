"""
Net sessions: group per-transmission clips that are close together in time
and splice them into one file with a short beep at every join.

With split_on_transmission the engine already stops writing while squelch is
closed (process_outputs in src/output.cpp), so clips carry no dead air - but
nothing marks where one transmission ends and the next begins. Joining clips
back to back would hide every change of speaker; the beep restores that
boundary for a listener or a transcription model. A JSON sidecar records where
each transmission sits in the merged file, for aligning a transcript later.
"""
import array
import calendar
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import platform_compat

SAMPLE_RATE = 16000  # Whisper's native rate - everything is decoded to this
SESSIONS_DIRNAME = "sessions"
AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg"}

BEEP_PAD_SECONDS = 0.08
BEEP_TONE_SECONDS = 0.12
BEEP_FADE_SECONDS = 0.01
BEEP_FREQUENCY_HZ = 880.0
BEEP_AMPLITUDE = 0.25

# The engine names split files <template>_<YYYYMMDD>_<HHMMSS>[_<freq Hz>]; with
# split_include_transmission_start a part carries the transmission start and
# then its own start, so the last timestamp in the name is the clip's own.
_TIMESTAMP_RE = re.compile(r"_(\d{8})_(\d{6})(?![0-9])")

_duration_cache = {}
_duration_cache_lock = threading.Lock()
_merge_lock = threading.Lock()


def ffmpeg_exe():
    """A system ffmpeg if there is one, else the binary bundled with the
    imageio-ffmpeg pip package, so no separate install is needed. None if
    neither exists (e.g. 32-bit ARM, which has no imageio-ffmpeg wheel)."""
    system = shutil.which("ffmpeg")
    if system:
        return system
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        return None


def ffmpeg_available():
    return ffmpeg_exe() is not None


def clip_timestamp(filename):
    """Returns 'YYYYMMDD_HHMMSS' from an engine-written filename, or None."""
    matches = _TIMESTAMP_RE.findall(filename)
    if not matches:
        return None
    date_part, time_part = matches[-1]
    try:
        datetime.strptime(date_part + time_part, "%Y%m%d%H%M%S")
    except ValueError:
        return None
    return f"{date_part}_{time_part}"


def timestamp_seconds(timestamp):
    """Seconds for comparing clips. The zone is whatever the engine wrote (UTC
    unless localtime = true) - only differences between clips are used, so
    treating it as UTC here is safe."""
    return calendar.timegm(datetime.strptime(timestamp, "%Y%m%d_%H%M%S").timetuple())


def group_into_sessions(clips, gap_seconds):
    """clips: dicts with "start" and "duration" in seconds. A new session
    starts when the silence since the end of everything before it exceeds
    gap_seconds."""
    sessions = []
    current = []
    current_end = 0.0
    for clip in sorted(clips, key=lambda c: c["start"]):
        if current and clip["start"] - current_end > gap_seconds:
            sessions.append(current)
            current = []
        end = clip["start"] + clip["duration"]
        current_end = max(current_end, end) if current else end
        current.append(clip)
    if current:
        sessions.append(current)
    return sessions


def beep_pcm(sample_rate=SAMPLE_RATE):
    """A short, quiet tone with a little silence either side, as signed
    16-bit little-endian mono PCM."""
    pad = [0] * int(sample_rate * BEEP_PAD_SECONDS)
    tone_len = int(sample_rate * BEEP_TONE_SECONDS)
    fade_len = int(sample_rate * BEEP_FADE_SECONDS)
    tone = []
    for i in range(tone_len):
        envelope = min(1.0, i / fade_len, (tone_len - 1 - i) / fade_len)
        value = BEEP_AMPLITUDE * envelope * math.sin(2 * math.pi * BEEP_FREQUENCY_HZ * i / sample_rate)
        tone.append(int(32767 * value))
    samples = array.array("h", pad + tone + pad)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()


def decode_pcm(path):
    """Decodes any audio file to 16 kHz mono s16le. Decoding, rather than
    reading a duration from the header, is what makes offsets exact: the
    engine writes VBR MP3 with no header to read a duration from."""
    result = subprocess.run(
        [ffmpeg_exe(), "-v", "error", "-nostdin", "-i", path, "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-"],
        capture_output=True,
        **platform_compat.no_window(),
    )
    if result.returncode != 0:
        raise RuntimeError(f"Could not decode {os.path.basename(path)}: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def pcm_seconds(pcm):
    return len(pcm) / 2 / SAMPLE_RATE


def clip_duration(path):
    stat = os.stat(path)
    key = (path, stat.st_size, stat.st_mtime_ns)
    with _duration_cache_lock:
        if key in _duration_cache:
            return _duration_cache[key]
    duration = pcm_seconds(decode_pcm(path))
    with _duration_cache_lock:
        _duration_cache[key] = duration
    return duration


def find_clips(base_dir, date):
    """Clips under base_dir whose filename timestamp falls on date
    ('YYYYMMDD', or a tuple of them). Anything inside a sessions/ folder is a
    previous merge's output, never an input."""
    dates = (date,) if isinstance(date, str) else tuple(date)
    clips = []
    if not os.path.isdir(base_dir):
        return clips
    for root, dirs, files in os.walk(base_dir):
        dirs[:] = [d for d in dirs if d != SESSIONS_DIRNAME]
        for name in files:
            if os.path.splitext(name)[1].lower() not in AUDIO_EXTENSIONS:
                continue
            timestamp = clip_timestamp(name)
            if timestamp is None or not timestamp.startswith(dates):
                continue
            path = os.path.join(root, name)
            rel = os.path.relpath(path, base_dir).replace(os.sep, "/")
            clips.append({
                "path": path,
                "rel": rel,
                "dir": os.path.dirname(rel),
                "timestamp": timestamp,
                "start": timestamp_seconds(timestamp),
            })
    return clips


def session_output_rel(first_clip_rel, clip_count):
    directory, name = os.path.split(first_clip_rel)
    stem = os.path.splitext(name)[0]
    return "/".join(p for p in (directory, SESSIONS_DIRNAME, f"{stem}_session_{clip_count}.mp3") if p)


_DAY_FOLDERS = re.compile(r"(^|/)\d{4}/\d{2}/\d{2}$")


def _station(directory):
    """The frequency's folder, without the dated YYYY/MM/DD part, so a net
    can be followed across midnight into the next day's folder."""
    return _DAY_FOLDERS.sub("", directory)


def _shift_day(date, days):
    return (datetime.strptime(date, "%Y%m%d") + timedelta(days=days)).strftime("%Y%m%d")


def _measure(clip):
    if "duration" not in clip:
        clip["duration"] = clip_duration(clip["path"])
    return clip


def _continuing(clips, end, gap_seconds):
    """The leading clips that carry on a session ending at `end`."""
    chained = []
    for clip in sorted(clips, key=lambda c: c["start"]):
        if clip["start"] - end > gap_seconds:
            break
        chained.append(_measure(clip))
        end = max(end, clip["start"] + clip["duration"])
    return chained


def list_sessions(base_dir, date, gap_seconds):
    """Sessions that start on date. One that runs past midnight is listed
    whole on its first day, and not again on the next."""
    before, after = _shift_day(date, -1), _shift_day(date, 1)
    nearby = {}
    for clip in find_clips(base_dir, (before, date, after)):
        nearby.setdefault((_station(clip["dir"]), clip["timestamp"][:8]), []).append(clip)
    clips = [c for (_, day), cs in nearby.items() if day == date for c in cs]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for clip, duration in zip(clips, pool.map(lambda c: clip_duration(c["path"]), clips)):
            clip["duration"] = duration

    by_station = {}
    for clip in clips:
        by_station.setdefault(_station(clip["dir"]), []).append(clip)

    groups = []
    for station, day_clips in sorted(by_station.items()):
        day_clips.sort(key=lambda c: c["start"])
        yesterday = nearby.get((station, before))
        if yesterday:
            last = _measure(max(yesterday, key=lambda c: c["start"]))
            carried = _continuing(day_clips, last["start"] + last["duration"], gap_seconds)
            day_clips = day_clips[len(carried):]  # listed under yesterday
        if not day_clips:
            continue
        station_groups = group_into_sessions(day_clips, gap_seconds)
        tail = station_groups[-1]
        tail_end = max(c["start"] + c["duration"] for c in tail)
        tail.extend(_continuing(nearby.get((station, after), []), tail_end, gap_seconds))
        groups.extend(station_groups)

    sessions = []
    for group in groups:
        if len(group) < 2:
            continue  # a lone transmission has nothing to join
        output_rel = session_output_rel(group[0]["rel"], len(group))
        last = group[-1]
        sessions.append({
            "dir": group[0]["dir"],
            "clips": [c["rel"] for c in group],
            "clip_count": len(group),
            "first_timestamp": group[0]["timestamp"],
            "last_timestamp": last["timestamp"],
            "span_seconds": round(last["start"] + last["duration"] - group[0]["start"], 1),
            "speech_seconds": round(sum(c["duration"] for c in group), 1),
            "output": output_rel,
            "merged": os.path.isfile(os.path.join(base_dir, output_rel)),
        })
    return sessions


def merge_clips(base_dir, clip_rels):
    """Writes the merged session and its sidecar; returns their paths
    relative to base_dir. clip_rels must already be validated as safe."""
    clips = []
    for rel in clip_rels:
        timestamp = clip_timestamp(os.path.basename(rel))
        if timestamp is None:
            raise ValueError(f"No transmission timestamp in filename: {rel}")
        clips.append({"rel": rel, "path": os.path.join(base_dir, rel), "timestamp": timestamp, "start": timestamp_seconds(timestamp)})
    clips.sort(key=lambda c: c["start"])

    output_rel = session_output_rel(clips[0]["rel"], len(clips))
    output_path = os.path.join(base_dir, output_rel)
    sidecar_path = os.path.splitext(output_path)[0] + ".json"
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    tmp_path = output_path + ".tmp"

    beep = beep_pcm()
    beep_seconds = pcm_seconds(beep)
    transmissions = []

    with _merge_lock, tempfile.TemporaryFile() as encoder_log:
        encoder = subprocess.Popen(
            [ffmpeg_exe(), "-v", "error", "-nostdin", "-y", "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", "-",
             "-c:a", "libmp3lame", "-q:a", "6", "-f", "mp3", tmp_path],
            stdin=subprocess.PIPE, stderr=encoder_log, **platform_compat.no_window(),
        )
        try:
            offset = 0.0
            for index, clip in enumerate(clips):
                pcm = decode_pcm(clip["path"])
                if index:
                    encoder.stdin.write(beep)
                    offset += beep_seconds
                duration = pcm_seconds(pcm)
                transmissions.append({
                    "index": index + 1,
                    "source": clip["rel"],
                    "original_timestamp": clip["timestamp"],
                    "offset_seconds": round(offset, 3),
                    "duration_seconds": round(duration, 3),
                })
                encoder.stdin.write(pcm)
                offset += duration
            encoder.stdin.close()
            if encoder.wait() != 0:
                encoder_log.seek(0)
                raise RuntimeError(f"ffmpeg failed to encode the session: {encoder_log.read().decode(errors='replace').strip()}")
        except BaseException:
            if encoder.poll() is None:
                encoder.kill()
                encoder.wait()
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise

    platform_compat.replace(tmp_path, output_path)
    sidecar = {
        "session_file": os.path.basename(output_path),
        "sample_rate": SAMPLE_RATE,
        "beep_seconds": round(beep_seconds, 3),
        "timestamp_basis": "original_timestamp is as written in each clip's filename by rtl_airband: UTC unless the config sets localtime = true",
        "transmissions": transmissions,
    }
    with open(sidecar_path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(sidecar, f, indent=2)
    platform_compat.replace(sidecar_path + ".tmp", sidecar_path)

    return output_rel, os.path.relpath(sidecar_path, base_dir).replace(os.sep, "/"), len(transmissions)
