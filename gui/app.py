"""
RTLSDR-Airband config editor + process manager GUI.

Run with:  python3 app.py           (this computer only)
      or:  python3 app.py --lan     (also other devices; they need a password)
Then open  http://localhost:5050
"""
import argparse
import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import time

import libconf
from flask import Flask, Response, abort, jsonify, redirect, request, send_from_directory, session

import config_io
import search
import security
import sessions
import transcribe
from live_audio import LiveAudioManager
from process_manager import ProcessManager

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIGS_DIR = os.path.join(BASE_DIR, "configs")
STATE_PATH = os.path.join(BASE_DIR, "state.json")
DEFAULT_RECORDINGS_DIR = os.path.expanduser("~/airband-recordings")
AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg"}
LIVE_PORT_BASE = 17300
LIVE_PORT_MAX = LIVE_PORT_BASE + 999
DEFAULT_SESSION_GAP_SECONDS = 60
DEFAULT_LIVE_SAMPLE_RATE = 16000  # matches WAVE_RATE for an -DNFM=ON build; 8000 for AM-only builds

app = Flask(__name__, static_folder="static", template_folder="templates")
app.json.sort_keys = False
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Strict",
    PERMANENT_SESSION_LIFETIME=30 * 24 * 3600,
)
proc_mgr = ProcessManager()
live_mgr = LiveAudioManager()
transcription_jobs = transcribe.TranscriptionJobs()

STARTER_CONFIG = "ham_2m_fm.conf"
VALID_FILENAME = re.compile(r"^[A-Za-z0-9_.-]+\.conf$")


def load_state():
    if os.path.isfile(STATE_PATH):
        with open(STATE_PATH) as f:
            state = json.load(f)
    else:
        state = {}
    state.setdefault("active_config", STARTER_CONFIG)
    state.setdefault("binary_path", "rtl_airband")
    state.setdefault("recordings_dir", DEFAULT_RECORDINGS_DIR)
    state.setdefault("live_sample_rate", DEFAULT_LIVE_SAMPLE_RATE)
    state.setdefault("session_gap_seconds", DEFAULT_SESSION_GAP_SECONDS)
    state.setdefault("whisper_model", transcribe.DEFAULT_MODEL)
    state.setdefault("whisper_languages", list(transcribe.DEFAULT_LANGUAGES))
    state.setdefault("whisper_task", "transcribe")
    state.setdefault("denoise", "off")
    if state["active_config"] == STARTER_CONFIG:
        starter = os.path.join(CONFIGS_DIR, STARTER_CONFIG)
        if not os.path.exists(starter):
            with open(starter, "w") as f:
                f.write(config_io.starter_config_text(state["recordings_dir"]))
    return state


def save_state(state):
    with open(STATE_PATH, "w") as f:
        json.dump(state, f, indent=2)


def safe_config_path(filename):
    if not VALID_FILENAME.match(filename or ""):
        raise ValueError("Invalid config filename")
    path = os.path.normpath(os.path.join(CONFIGS_DIR, filename))
    if not path.startswith(CONFIGS_DIR + os.sep):
        raise ValueError("Invalid config filename")
    return path


@app.before_request
def guard_access():
    state = load_state()
    if state.get("secret_key"):
        app.secret_key = state["secret_key"]
    password_set = bool(state.get("password_hash"))
    logged_in = password_set and bool(app.secret_key) and session.get("auth") == security.session_token(state)
    denied = security.access_decision(
        request.method, request.path, request.host, request.headers.get("Origin"),
        request.remote_addr, password_set, logged_in)
    if denied is None:
        return None
    status, reason = denied
    if request.path.startswith(("/api/", "/audio/")):
        return jsonify({"error": reason}), status
    if status == 401:
        return redirect("/login")
    return Response(reason, status, mimetype="text/plain")


def login_html(error=""):
    with open(os.path.join(app.root_path, app.template_folder, "login.html"), encoding="utf-8") as f:
        return f.read().replace("<!--ERROR-->", error)


@app.get("/login")
def login_page():
    return login_html()


@app.post("/login")
def login():
    state = load_state()
    if not security.password_matches(state, request.form.get("password")):
        time.sleep(security.FAILED_LOGIN_DELAY)
        return login_html('<p class="save-msg error">Wrong password.</p>'), 401
    session.permanent = True
    session["auth"] = security.session_token(state)
    return redirect("/")


@app.get("/logout")
def logout():
    session.clear()
    return redirect("/login")


@app.get("/")
def index():
    return send_from_directory(app.template_folder, "index.html")


@app.get("/api/configs")
def list_configs():
    files = sorted(f for f in os.listdir(CONFIGS_DIR) if f.endswith(".conf"))
    state = load_state()
    return jsonify({"files": files, "active": state.get("active_config")})


@app.post("/api/configs")
def create_config():
    body = request.get_json(force=True)
    filename = body.get("filename", "")
    if not filename.endswith(".conf"):
        filename += ".conf"
    path = safe_config_path(filename)
    if os.path.exists(path):
        return jsonify({"error": "A config with that name already exists"}), 409
    with open(path, "w") as f:
        f.write(config_io.starter_config_text(load_state()["recordings_dir"]))
    return jsonify({"ok": True, "filename": filename})


@app.post("/api/configs/select")
def select_config():
    body = request.get_json(force=True)
    filename = body.get("filename", "")
    safe_config_path(filename)  # validates existence path shape
    state = load_state()
    state["active_config"] = filename
    save_state(state)
    return jsonify({"ok": True})


@app.get("/api/config")
def get_config():
    state = load_state()
    path = safe_config_path(state["active_config"])
    with open(path) as f:
        text = f.read()
    try:
        data = config_io.parse_text(text)
        error = None
    except libconf.ConfigParseError as e:
        data = None
        error = str(e)
    return jsonify({"filename": state["active_config"], "data": data, "raw": text, "error": error})


@app.post("/api/config")
def save_config():
    state = load_state()
    path = safe_config_path(state["active_config"])
    body = request.get_json(force=True)
    data = body.get("data")
    try:
        text = config_io.dump_text(data)
    except Exception as e:
        return jsonify({"error": f"Could not serialize config: {e}"}), 400
    with open(path, "w") as f:
        f.write(text)
    return jsonify({"ok": True, "raw": text})


@app.post("/api/config/raw")
def save_raw_config():
    state = load_state()
    path = safe_config_path(state["active_config"])
    body = request.get_json(force=True)
    text = body.get("raw", "")
    try:
        config_io.parse_text(text)  # validate syntax before writing
    except libconf.ConfigParseError as e:
        return jsonify({"error": f"Syntax error: {e}"}), 400
    with open(path, "w") as f:
        f.write(text)
    return jsonify({"ok": True})


@app.post("/api/config/validate")
def validate_raw_config():
    body = request.get_json(force=True)
    text = body.get("raw", "")
    try:
        config_io.parse_text(text)
        return jsonify({"ok": True})
    except libconf.ConfigParseError as e:
        return jsonify({"ok": False, "error": str(e)})


@app.get("/api/settings")
def get_settings():
    state = load_state()
    return jsonify({
        "binary_path": state.get("binary_path", "rtl_airband"),
        "recordings_dir": state.get("recordings_dir", DEFAULT_RECORDINGS_DIR),
        "live_sample_rate": state.get("live_sample_rate", DEFAULT_LIVE_SAMPLE_RATE),
        "session_gap_seconds": state.get("session_gap_seconds", DEFAULT_SESSION_GAP_SECONDS),
        "whisper_model": state["whisper_model"],
        "whisper_languages": state["whisper_languages"],
        "whisper_task": state["whisper_task"],
        "denoise": state["denoise"],
        "live_port_base": LIVE_PORT_BASE,
        "live_port_max": LIVE_PORT_MAX,
        "password_set": bool(state.get("password_hash")),
        "lan_mode": app.config.get("LAN_MODE", False),
        "remote_client": request.remote_addr not in ("127.0.0.1", "::1"),
    })


@app.post("/api/settings")
def update_settings():
    body = request.get_json(force=True)
    state = load_state()
    if "binary_path" in body:
        state["binary_path"] = body["binary_path"]
    if "recordings_dir" in body:
        state["recordings_dir"] = body["recordings_dir"]
    if "live_sample_rate" in body:
        state["live_sample_rate"] = body["live_sample_rate"]
    if "session_gap_seconds" in body:
        state["session_gap_seconds"] = body["session_gap_seconds"]
    if "whisper_model" in body:
        if body["whisper_model"] not in transcribe.MODEL_CHOICES:
            return jsonify({"error": "Unknown model"}), 400
        state["whisper_model"] = body["whisper_model"]
    if "whisper_languages" in body:
        langs = body["whisper_languages"]
        if not isinstance(langs, list) or not langs or not all(isinstance(l, str) and transcribe.LANGUAGE_CODE_RE.match(l) for l in langs):
            return jsonify({"error": "Languages must be a list of codes like en, gu, hi"}), 400
        state["whisper_languages"] = langs
    if "whisper_task" in body:
        if body["whisper_task"] not in transcribe.TASKS:
            return jsonify({"error": "Unknown task"}), 400
        state["whisper_task"] = body["whisper_task"]
    if "denoise" in body:
        if body["denoise"] not in transcribe.DENOISE_FILTERS:
            return jsonify({"error": "Unknown denoise level"}), 400
        state["denoise"] = body["denoise"]
    if "password" in body:
        password = body["password"]
        if not isinstance(password, str):
            return jsonify({"error": "Password must be text"}), 400
        if password == "":
            state.pop("password_hash", None)
        elif len(password) < security.MIN_PASSWORD_LENGTH:
            return jsonify({"error": f"Use at least {security.MIN_PASSWORD_LENGTH} characters"}), 400
        else:
            state["password_hash"] = security.hash_password(password)
            state.setdefault("secret_key", secrets.token_hex(32))
            app.secret_key = state["secret_key"]
            try:
                session["auth"] = security.session_token(state)  # changing it shouldn't log out whoever changed it
            except RuntimeError:
                pass  # first password ever: this request's session opened before the key existed; local users don't need one
    save_state(state)
    return jsonify({"ok": True})


@app.get("/api/live/<int:port>/chunk")
def live_chunk(port):
    if not (LIVE_PORT_BASE <= port <= LIVE_PORT_MAX):
        abort(400)
    since = int(request.args.get("since", 0))
    channel = live_mgr.get(port)
    if channel.error is not None:
        return jsonify({"error": f"Could not listen on port {port}: {channel.error}"}), 400
    chunk, next_offset = channel.read_since(since)
    return jsonify({"chunk": base64.b64encode(chunk).decode("ascii"), "next": next_offset})


def safe_recordings_subpath(base_dir, relpath):
    """Resolves relpath under base_dir, refusing any path that escapes it."""
    base = os.path.abspath(base_dir)
    target = os.path.abspath(os.path.join(base, relpath))
    if target != base and not target.startswith(base + os.sep):
        raise ValueError("Path escapes recordings directory")
    return target


@app.get("/api/recordings")
def list_recordings():
    state = load_state()
    base_dir = state.get("recordings_dir", DEFAULT_RECORDINGS_DIR)
    entries = []
    if os.path.isdir(base_dir):
        for root, _dirs, files in os.walk(base_dir):
            for fname in files:
                ext = os.path.splitext(fname)[1].lower()
                if ext not in AUDIO_EXTENSIONS:
                    continue
                full = os.path.join(root, fname)
                try:
                    stat = os.stat(full)
                except OSError:
                    continue
                rel = os.path.relpath(full, base_dir)
                entries.append({
                    "path": rel.replace(os.sep, "/"),
                    "name": fname,
                    "bytes": stat.st_size,
                    "mtime": stat.st_mtime,
                    "date": time.strftime("%Y-%m-%d", time.localtime(stat.st_mtime)),
                })
    entries.sort(key=lambda e: e["mtime"], reverse=True)
    return jsonify({"base_dir": base_dir, "exists": os.path.isdir(base_dir), "recordings": entries})


def folder_opener_command(path):
    """Picks a command to open `path` in the desktop file manager of whatever
    machine this server process is running on. Returns None if none is found
    (e.g. a headless box) - opening a folder only makes sense when the GUI
    runs directly on a machine with its own desktop, not over an SSH tunnel
    from a remote client."""
    for candidate in ("xdg-open", "open"):  # Linux, then macOS
        if shutil.which(candidate):
            return [candidate, path]
    if os.name == "nt" and shutil.which("explorer"):
        return ["explorer", path]
    return None


@app.post("/api/recordings/open")
def open_recordings_folder():
    state = load_state()
    base_dir = state.get("recordings_dir", DEFAULT_RECORDINGS_DIR)
    if not os.path.isdir(base_dir):
        return jsonify({"error": f"Folder does not exist yet: {base_dir}"}), 400
    command = folder_opener_command(base_dir)
    if command is None:
        return jsonify({"error": "No file manager opener found on this machine. This only works when the GUI runs on the same machine as its own desktop, not headless/over SSH."}), 400
    try:
        subprocess.Popen(command)
    except OSError as e:
        return jsonify({"error": str(e)}), 500
    return jsonify({"ok": True})


@app.delete("/api/recordings/<path:relpath>")
def delete_recording(relpath):
    state = load_state()
    base_dir = state.get("recordings_dir", DEFAULT_RECORDINGS_DIR)
    try:
        full = safe_recordings_subpath(base_dir, relpath)
    except ValueError:
        abort(403)
    if not os.path.isfile(full):
        abort(404)
    os.remove(full)
    return jsonify({"ok": True})


@app.get("/api/sessions")
def list_sessions():
    state = load_state()
    base_dir = state.get("recordings_dir", DEFAULT_RECORDINGS_DIR)
    date = request.args.get("date", "").replace("-", "")
    if not re.fullmatch(r"\d{8}", date):
        return jsonify({"error": "date must be YYYY-MM-DD"}), 400
    try:
        gap = float(request.args.get("gap", state.get("session_gap_seconds", DEFAULT_SESSION_GAP_SECONDS)))
    except ValueError:
        return jsonify({"error": "gap must be a number of seconds"}), 400
    if not sessions.ffmpeg_available():
        return jsonify({"ffmpeg": False, "sessions": []})
    try:
        found = sessions.list_sessions(base_dir, date, gap)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 500
    for s in found:
        s["transcripts"] = transcribe.available_transcripts(base_dir, s["output"]) if s["merged"] else []
    return jsonify({"ffmpeg": True, "sessions": found})


@app.post("/api/sessions/merge")
def merge_session():
    state = load_state()
    base_dir = state.get("recordings_dir", DEFAULT_RECORDINGS_DIR)
    clips = (request.get_json(force=True) or {}).get("clips") or []
    if len(clips) < 2 or len(set(clips)) != len(clips):
        return jsonify({"error": "Pick at least two distinct clips to merge"}), 400
    for rel in clips:
        try:
            full = safe_recordings_subpath(base_dir, rel)
        except ValueError:
            abort(403)
        if not os.path.isfile(full) or os.path.splitext(full)[1].lower() not in AUDIO_EXTENSIONS:
            return jsonify({"error": f"Not a recording: {rel}"}), 400
        if sessions.SESSIONS_DIRNAME in rel.split("/"):
            return jsonify({"error": "A merged session can't be merged again"}), 400
    if not sessions.ffmpeg_available():
        return jsonify({"error": "ffmpeg is not available - run: pip install -r requirements.txt"}), 400
    try:
        output, sidecar, count = sessions.merge_clips(base_dir, clips)
    except (RuntimeError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True, "output": output, "sidecar": sidecar, "transmissions": count})


@app.get("/api/transcription")
def transcription_status():
    state = load_state()
    available = transcribe.whisper_available()
    return jsonify({
        "available": available,
        "model_downloaded": available and transcribe.model_downloaded(state["whisper_model"]),
        "jobs": transcription_jobs.list(),
    })


@app.post("/api/transcription/jobs")
def submit_transcription():
    state = load_state()
    base_dir = state.get("recordings_dir", DEFAULT_RECORDINGS_DIR)
    body = request.get_json(force=True) or {}
    session_rel = body.get("session", "")
    denoise = body.get("denoise", state["denoise"])
    if denoise not in transcribe.DENOISE_FILTERS:
        return jsonify({"error": "Unknown denoise level"}), 400
    try:
        full = safe_recordings_subpath(base_dir, session_rel)
    except ValueError:
        abort(403)
    if (not full.endswith(".mp3") or sessions.SESSIONS_DIRNAME not in session_rel.split("/")
            or not os.path.isfile(full) or not os.path.isfile(os.path.splitext(full)[0] + ".json")):
        return jsonify({"error": "Only a merged net session can be transcribed"}), 400
    if not transcribe.whisper_available():
        return jsonify({"error": "Transcription isn't installed - run: pip install -r requirements.txt"}), 400
    job = transcription_jobs.submit(base_dir, session_rel, state["whisper_task"], denoise, state["whisper_languages"], state["whisper_model"])
    return jsonify(job)


@app.get("/api/search")
def search_transcripts():
    state = load_state()
    dates = {}
    for key in ("from", "to"):
        value = request.args.get(key, "")
        if value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return jsonify({"error": f"{key} must be YYYY-MM-DD"}), 400
        dates[key] = value or None
    hits = search.search_transcripts(
        state.get("recordings_dir", DEFAULT_RECORDINGS_DIR), request.args.get("q", ""),
        date_from=dates["from"], date_to=dates["to"])
    return jsonify({"hits": hits, "limit_reached": len(hits) >= 200})


@app.get("/audio/<path:relpath>")
def serve_audio(relpath):
    state = load_state()
    base_dir = state.get("recordings_dir", DEFAULT_RECORDINGS_DIR)
    try:
        full = safe_recordings_subpath(base_dir, relpath)
    except ValueError:
        abort(403)
    if not os.path.isfile(full):
        abort(404)
    directory, filename = os.path.split(full)
    return send_from_directory(directory, filename)


@app.get("/api/process/status")
def process_status():
    return jsonify(proc_mgr.status())


@app.get("/api/process/logs")
def process_logs():
    since = int(request.args.get("since", 0))
    lines = proc_mgr.logs(since)
    return jsonify({"lines": lines, "next": since + len(lines)})


@app.post("/api/process/start")
def process_start():
    state = load_state()
    config_path = safe_config_path(state["active_config"])
    try:
        proc_mgr.start(state.get("binary_path", "rtl_airband"), config_path)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True})


@app.post("/api/process/stop")
def process_stop():
    proc_mgr.stop()
    return jsonify({"ok": True})


@app.post("/api/process/restart")
def process_restart():
    state = load_state()
    config_path = safe_config_path(state["active_config"])
    try:
        proc_mgr.restart(state.get("binary_path", "rtl_airband"), config_path)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Frequency Recorder GUI")
    parser.add_argument("--lan", action="store_true",
                        help="also accept other devices on the network (they must log in with the password set in the GUI)")
    parser.add_argument("--port", type=int, default=5050)
    args = parser.parse_args()
    if not os.path.isfile(STATE_PATH):
        save_state(load_state())
    app.config["LAN_MODE"] = args.lan
    app.secret_key = load_state().get("secret_key")
    if args.lan and not load_state().get("password_hash"):
        print("Other devices will be refused until you set a password (Process Control tab, on this computer).")
    app.run(host="0.0.0.0" if args.lan else "127.0.0.1", port=args.port, debug=False)
