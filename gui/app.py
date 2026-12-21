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
import signal
import subprocess
import tempfile
import time

import libconf
from flask import Flask, Response, abort, jsonify, redirect, request, send_from_directory, session

import activity
import config_io
import platform_compat
import search
import security
import sessions
import settings_store
import storage
import transcribe
from live_audio import LiveAudioManager
from process_manager import ProcessManager

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Where an installer puts its own copy of rtl_airband, used when the binary
# setting is a bare name that isn't on PATH.
ENGINE_DIR = os.path.join(BASE_DIR, "engine")
CONFIGS_DIR = os.path.join(BASE_DIR, "configs")
STATE_PATH = os.environ.get("FREQUENCY_RECORDER_STATE") or os.path.join(BASE_DIR, "state.json")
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
retention_worker = storage.RetentionWorker(lambda: load_state())

STARTER_CONFIG = settings_store.STARTER_CONFIG
VALID_FILENAME = re.compile(r"^[A-Za-z0-9_.-]+\.conf$")


def load_state():
    state = settings_store.load(STATE_PATH)
    if state["active_config"] == STARTER_CONFIG:
        starter = os.path.join(CONFIGS_DIR, STARTER_CONFIG)
        if not os.path.exists(starter):
            with open(starter, "w", encoding="utf-8") as f:
                f.write(config_io.starter_config_text(state["recordings_dir"]))
    return state


def save_state(state):
    settings_store.save(STATE_PATH, state)


@app.errorhandler(ValueError)
def bad_request(e):
    return jsonify({"error": str(e)}), 400


def engine_binary(state):
    return platform_compat.find_engine(state.get("binary_path") or "rtl_airband", ENGINE_DIR)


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
    with open(path, "w", encoding="utf-8") as f:
        f.write(config_io.starter_config_text(load_state()["recordings_dir"]))
    return jsonify({"ok": True, "filename": filename})


@app.post("/api/configs/select")
def select_config():
    body = request.get_json(force=True)
    filename = body.get("filename", "")
    if not os.path.isfile(safe_config_path(filename)):
        return jsonify({"error": f"No config named {filename}"}), 404
    settings_store.update(STATE_PATH, lambda s: s.__setitem__("active_config", filename))
    return jsonify({"ok": True})


@app.get("/api/config")
def get_config():
    state = load_state()
    path = safe_config_path(state["active_config"])
    with open(path, encoding="utf-8") as f:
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
    backup = None
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            old_text = f.read()
        header, other_comments = config_io.split_comments(old_text)
        text = header + text
        if other_comments and not os.path.exists(path + ".orig"):
            shutil.copyfile(path, path + ".orig")
            backup = os.path.basename(path) + ".orig"
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return jsonify({"ok": True, "raw": text, "comments_backup": backup})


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
    with open(path, "w", encoding="utf-8") as f:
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
        "auto_restart_engine": state["auto_restart_engine"],
        "start_engine_on_launch": state["start_engine_on_launch"],
        "retention_days": state["retention_days"],
        "live_port_base": LIVE_PORT_BASE,
        "live_port_max": LIVE_PORT_MAX,
        "password_set": bool(state.get("password_hash")),
        "lan_mode": app.config.get("LAN_MODE", False),
        "remote_client": request.remote_addr not in ("127.0.0.1", "::1"),
    })


@app.post("/api/settings")
def update_settings():
    body = request.get_json(force=True)
    if not isinstance(body, dict):
        raise ValueError("Expected a JSON object")
    changes = settings_store.validate_changes(body)
    password = body.get("password")
    if password is not None:
        if not isinstance(password, str):
            raise ValueError("Password must be text")
        if password and len(password) < security.MIN_PASSWORD_LENGTH:
            raise ValueError(f"Use at least {security.MIN_PASSWORD_LENGTH} characters")

    def apply(state):
        state.update(changes)
        if password == "":
            state.pop("password_hash", None)
        elif password:
            state["password_hash"] = security.hash_password(password)
            state.setdefault("secret_key", secrets.token_hex(32))

    state = settings_store.update(STATE_PATH, apply)
    proc_mgr.auto_restart = state["auto_restart_engine"]
    if password:
        app.secret_key = state["secret_key"]
        try:
            session["auth"] = security.session_token(state)  # changing it shouldn't log out whoever changed it
        except RuntimeError:
            pass  # first password ever: this request's session opened before the key existed; local users don't need one
    return jsonify({"ok": True, "recordings_dir": state["recordings_dir"]})


@app.get("/api/live/<int:port>/chunk")
def live_chunk(port):
    if not (LIVE_PORT_BASE <= port <= LIVE_PORT_MAX):
        abort(400)
    since = request.args.get("since", 0, type=int)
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
        if sessions.SESSIONS_DIRNAME in re.split(r"[\\/]", rel):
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
    if (not full.endswith(".mp3") or sessions.SESSIONS_DIRNAME not in re.split(r"[\\/]", session_rel)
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
    status = proc_mgr.status()
    try:
        status["disk"] = storage.disk_status(load_state()["recordings_dir"])
    except OSError:
        status["disk"] = None
    return jsonify(status)


# Outside the project folder: the engine rewrites it every second, which
# shouldn't wear a flash drive or show up in git.
SUGGESTED_STATS_PATH = os.path.join(tempfile.gettempdir(), "frequency-recorder-stats.txt")


@app.get("/api/activity")
def activity_history():
    days = min(max(request.args.get("days", 14, type=int), 1), 90)
    return jsonify({"stations": activity.summarize(load_state()["recordings_dir"], days=days)})


@app.get("/api/activity/live")
def activity_live():
    with open(safe_config_path(load_state()["active_config"]), encoding="utf-8") as f:
        stats_path = activity.stats_path_from_config(f.read())
    result = {
        "stats_path": stats_path,
        "suggested_path": SUGGESTED_STATS_PATH,
        "running": proc_mgr.status()["running"],
        "age_seconds": None,
        "channels": [],
    }
    if stats_path and os.path.isfile(stats_path):
        result["age_seconds"] = round(time.time() - os.path.getmtime(stats_path), 1)
        with open(stats_path, encoding="utf-8", errors="replace") as f:
            result["channels"] = activity.live_levels(f.read())
    return jsonify(result)


@app.get("/api/storage")
def storage_info():
    """Disk use, plus what a retention of ?days= would delete right now -
    shown before the setting is saved, since saving it deletes files."""
    state = load_state()
    base_dir = state["recordings_dir"]
    days = request.args.get("days", state["retention_days"], type=int)
    expired = storage.expired_clips(base_dir, days)
    return jsonify({
        "disk": storage.disk_status(base_dir),
        "recordings_bytes": storage.folder_size(base_dir) if os.path.isdir(base_dir) else 0,
        "retention_days": state["retention_days"],
        "would_delete": {"days": days, "files": len(expired), "bytes": sum(size for _, size in expired)},
        "last_cleanup": retention_worker.last_result,
    })


@app.get("/api/process/logs")
def process_logs():
    lines, cursor = proc_mgr.logs_since(request.args.get("since", 0, type=int))
    return jsonify({"lines": lines, "next": cursor})


@app.post("/api/process/start")
def process_start():
    state = load_state()
    config_path = safe_config_path(state["active_config"])
    try:
        proc_mgr.start(engine_binary(state), config_path)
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
        proc_mgr.restart(engine_binary(state), config_path)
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

    state = load_state()
    proc_mgr.auto_restart = state["auto_restart_engine"]
    retention_worker.start()
    if state["start_engine_on_launch"]:
        try:
            proc_mgr.start(engine_binary(state), safe_config_path(state["active_config"]))
        except (RuntimeError, ValueError) as e:
            print(f"Could not start the engine at launch: {e}")

    def shut_down(signum, _frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, shut_down)  # systemd, kill
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, shut_down)  # Ctrl+Break, or closing the console, on Windows
    host = "0.0.0.0" if args.lan else "127.0.0.1"
    try:
        try:
            from waitress import serve
        except ImportError:
            app.run(host=host, port=args.port, debug=False)
        else:
            print(f"Frequency Recorder: http://{'localhost' if host == '127.0.0.1' else host}:{args.port}/")
            serve(app, host=host, port=args.port, threads=16)
    finally:
        proc_mgr.stop()  # end the engine cleanly so its open recording is closed properly
