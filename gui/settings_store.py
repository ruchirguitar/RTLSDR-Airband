"""The GUI's own settings (state.json): defaults, validation and safe saving.

Every value is checked on the way in, and again on load, so a bad value
written by an older version or by hand falls back to its default instead of
breaking every page that reads it. Writes go to a temporary file that
replaces the real one, so a crash mid-save can't leave half a file.
"""
import json
import os
import threading

import platform_compat
import transcribe

STARTER_CONFIG = "ham_2m_fm.conf"
SAMPLE_RATES = (8000, 16000)  # the engine's audio rate: 16000 with NFM built in, 8000 without

_lock = threading.RLock()


def _defaults():
    return {
        "active_config": STARTER_CONFIG,
        "binary_path": "rtl_airband",
        "recordings_dir": os.path.expanduser("~/airband-recordings"),
        "live_sample_rate": 16000,
        "session_gap_seconds": 60,
        "whisper_model": transcribe.DEFAULT_MODEL,
        "whisper_languages": list(transcribe.DEFAULT_LANGUAGES),
        "whisper_task": "transcribe",
        "denoise": "off",
        "auto_restart_engine": True,
        "start_engine_on_launch": False,
        "retention_days": 0,
    }


def _text(value, what):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} can't be empty")
    return value.strip()


def _path(value, what):
    return os.path.abspath(os.path.expanduser(_text(value, what)))


def _gap(value):
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        raise ValueError("The session gap must be a number of seconds") from None
    if not 1 <= seconds <= 3600:
        raise ValueError("The session gap must be between 1 and 3600 seconds")
    return seconds


def _rate(value):
    try:
        rate = int(value)
    except (TypeError, ValueError):
        rate = None
    if rate not in SAMPLE_RATES:
        raise ValueError("Live sample rate must be 16000 (engine built with NFM) or 8000")
    return rate


def _choice(options, what):
    def check(value):
        if value not in options:
            raise ValueError(f"Unknown {what}")
        return value
    return check


def _languages(value):
    if not isinstance(value, list) or not value or not all(
            isinstance(code, str) and transcribe.LANGUAGE_CODE_RE.match(code) for code in value):
        raise ValueError("Languages must be a list of codes like en, gu, hi")
    return list(value)


def _bool(value):
    if not isinstance(value, bool):
        raise ValueError("Expected true or false")
    return value


def _days(value):
    try:
        days = int(value)
    except (TypeError, ValueError):
        raise ValueError("Days must be a whole number") from None
    if not 0 <= days <= 3650:
        raise ValueError("Days must be between 0 (keep forever) and 3650")
    return days


VALIDATORS = {
    "active_config": lambda v: _text(v, "Config name"),
    "binary_path": lambda v: _text(v, "Binary path"),
    "recordings_dir": lambda v: _path(v, "Recordings folder"),
    "live_sample_rate": _rate,
    "session_gap_seconds": _gap,
    "whisper_model": _choice(transcribe.MODEL_CHOICES, "speech model"),
    "whisper_languages": _languages,
    "whisper_task": _choice(transcribe.TASKS, "output task"),
    "denoise": _choice(transcribe.DENOISE_FILTERS, "denoise level"),
    "auto_restart_engine": _bool,
    "start_engine_on_launch": _bool,
    "retention_days": _days,
}


def validate_changes(body):
    """The user-editable settings in body, normalised. Raises ValueError with
    a message fit for the user. Keys it doesn't know are left out."""
    return {key: VALIDATORS[key](value) for key, value in body.items() if key in VALIDATORS}


def load(path):
    with _lock:
        stored = {}
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as f:
                    stored = json.load(f)
                if not isinstance(stored, dict):
                    raise ValueError("not an object")
            except ValueError:
                os.replace(path, path + ".corrupt")
                stored = {}
    state = _defaults()
    for key, value in stored.items():
        if key in VALIDATORS:
            try:
                state[key] = VALIDATORS[key](value)
            except ValueError:
                pass
        else:
            state[key] = value  # password hash, session key
    return state


def save(path, state):
    with _lock:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
        platform_compat.replace(tmp, path)


def update(path, change):
    """load, change(state), save - as one step, so two requests saving at
    once can't overwrite each other's change."""
    with _lock:
        state = load(path)
        change(state)
        save(path, state)
        return state
