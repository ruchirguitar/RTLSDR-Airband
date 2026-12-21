"""Activity per frequency: history from recording filenames, and live levels
from the engine's stats file.

History counts clips, one per transmission, by the timestamp in their names.
That needs no audio decoding, so it stays fast with months of recordings.
Only the dated day folders inside the window are read.
"""
import math
import os
import re
from datetime import datetime, timedelta

import config_io
import sessions

_METRIC = re.compile(r'^(\w+)\{freq="([^"]+)"(?:,label="([^"]*)")?\}\s+(\S+)\s*$')


def stats_path_from_config(text):
    try:
        data = config_io.parse_text(text)
    except Exception:
        return None
    value = data.get("stats_filepath") if isinstance(data, dict) else None
    return value.get("value") if isinstance(value, dict) else None


def live_levels(text):
    """Per-frequency levels from a stats file in the engine's Prometheus text
    format. The engine reports dBFS for signal and noise only; dBFS is
    20*log10(raw) plus a fixed offset, which the noise pair gives us, so the
    squelch threshold can be drawn on the same scale."""
    metrics = {}
    for line in text.splitlines():
        match = _METRIC.match(line.strip())
        if not match:
            continue
        name, freq, label, value = match.groups()
        try:
            metrics.setdefault(freq, {"label": label})[name] = float(value)
        except ValueError:
            continue

    channels = []
    for freq, m in metrics.items():
        if "channel_signal_level" not in m:
            continue
        noise_raw, noise_dbfs = m.get("channel_noise_level"), m.get("channel_dbfs_noise_level")
        squelch_raw = m.get("channel_squelch_level")
        squelch_dbfs = None
        if noise_raw and noise_dbfs is not None and squelch_raw:
            offset = noise_dbfs - 20 * math.log10(noise_raw)
            squelch_dbfs = round(min(0.0, 20 * math.log10(squelch_raw) + offset), 2)
        channels.append({
            "freq": freq,
            "label": m["label"],
            "signal_dbfs": m.get("channel_dbfs_signal_level"),
            "noise_dbfs": noise_dbfs,
            "squelch_dbfs": squelch_dbfs,
            "open": bool(squelch_raw) and m["channel_signal_level"] >= squelch_raw,
            "open_count": int(m.get("channel_squelch_counter", 0)),
        })
    return sorted(channels, key=lambda c: c["freq"])


def _label(filename, stamp):
    """'145.500_2m_FM_calling_20261221_071500.mp3' -> '2m FM calling'."""
    stem = os.path.splitext(filename)[0]
    head = stem[: stem.find(stamp)].rstrip("_") if stamp in stem else stem
    head = re.sub(r"_\d{8}_\d{6}$", "", head)  # split_include_transmission_start adds a second stamp
    parts = head.split("_", 1)
    if len(parts) == 2 and re.fullmatch(r"\d+(\.\d+)?", parts[0]):
        return parts[1].replace("_", " ") or None
    return None


def _clip_stamps(folder):
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    found = []
    for name in names:
        if os.path.splitext(name)[1].lower() not in sessions.AUDIO_EXTENSIONS:
            continue
        stamp = sessions.clip_timestamp(name)
        if stamp:
            found.append((stamp, name))
    return found


def summarize(base_dir, days=14, now=None):
    now = now or datetime.now()
    if not os.path.isdir(base_dir):
        return []
    dates = [(now - timedelta(days=n)) for n in range(days - 1, -1, -1)]
    today = now.strftime("%Y%m%d")
    week_start = (now - timedelta(days=6)).strftime("%Y%m%d")

    stations = []
    for station in sorted(os.listdir(base_dir)):
        root = os.path.join(base_dir, station)
        if not os.path.isdir(root) or station.startswith("."):
            continue
        clips = _clip_stamps(root)  # recordings without dated subfolders
        for d in dates:
            clips += _clip_stamps(os.path.join(root, d.strftime("%Y"), d.strftime("%m"), d.strftime("%d")))
        window_start = dates[0].strftime("%Y%m%d")
        clips = [(s, n) for s, n in clips if window_start <= s[:8] <= today]

        per_day = {}
        hourly = [0] * 24
        for stamp, _ in clips:
            per_day[stamp[:8]] = per_day.get(stamp[:8], 0) + 1
            if stamp[:8] >= week_start:
                hourly[int(stamp[9:11])] += 1
        latest = max(clips, default=None)
        stations.append({
            "station": station,
            "label": _label(latest[1], latest[0]) if latest else None,
            "last_heard": latest[0] if latest else None,
            "today": per_day.get(today, 0),
            "week": sum(count for day, count in per_day.items() if day >= week_start),
            "daily": [{"date": d.strftime("%Y-%m-%d"), "count": per_day.get(d.strftime("%Y%m%d"), 0)} for d in dates],
            "hourly": hourly,
        })
    return stations
