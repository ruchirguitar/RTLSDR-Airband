"""Search across every transcript written by transcribe.py.

Transcripts are small JSON files next to their merged sessions, so a plain walk
of the recordings folder per query is fast enough for years of nets and needs
no index to keep in sync.
"""
import json
import os
import re

TRANSCRIPT_RE = re.compile(r"\.(transcript|translation)\.(off|light|strong)\.json$")
DENOISE_PREFERENCE = {"off": 0, "light": 1, "strong": 2}
# Whisper writes a callsign as "VU22PR", "VU2 2PR" or "VU 22 PR" depending on
# how it was spoken, so spaces and light punctuation are ignored on both sides.
# Only ASCII punctuation is dropped: stripping by Unicode category would also
# drop Gujarati and Hindi vowel signs.
_IGNORED = re.compile(r"[\s\-.,/_'\"]+")


def _compact(text):
    return _IGNORED.sub("", text.lower())


def _iter_transcripts(base_dir):
    for root, _dirs, files in os.walk(base_dir):
        if os.path.basename(root) != "sessions":
            continue
        for name in files:
            match = TRANSCRIPT_RE.search(name)
            if match:
                yield os.path.join(root, name), match.group(1), match.group(2)


def search_transcripts(base_dir, query, date_from=None, date_to=None, limit=200):
    """Transmissions whose text contains the query, newest first, one hit per
    transmission per task (the least-denoised variant wins). Dates are
    YYYY-MM-DD and compared with each transmission's own timestamp."""
    needle = _compact(query or "")
    if not needle or not os.path.isdir(base_dir):
        return []
    low = (date_from or "").replace("-", "")
    high = (date_to or "").replace("-", "")

    best = {}
    for path, kind, denoise in _iter_transcripts(base_dir):
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError):
            continue
        session_rel = os.path.relpath(path, base_dir)[: -len(f".{kind}.{denoise}.json")] + ".mp3"
        session_rel = session_rel.replace(os.sep, "/")
        task = "translate" if kind == "translation" else "transcribe"
        for tx in doc.get("transmissions", []):
            day = str(tx.get("original_timestamp", ""))[:8]
            if (low and day < low) or (high and day > high):
                continue
            if needle not in _compact(tx.get("text") or ""):
                continue
            key = (session_rel, task, tx.get("index"))
            if key in best and DENOISE_PREFERENCE[best[key]["denoise"]] <= DENOISE_PREFERENCE[denoise]:
                continue
            best[key] = {
                "session": session_rel,
                "task": task,
                "denoise": denoise,
                "index": tx.get("index"),
                "original_timestamp": tx.get("original_timestamp"),
                "offset_seconds": tx.get("offset_seconds", 0),
                "duration_seconds": tx.get("duration_seconds", 0),
                "language": tx.get("language"),
                "text": tx.get("text") or "",
            }

    hits = sorted(best.values(), key=lambda h: (h["original_timestamp"] or "", h["session"], h["index"] or 0), reverse=True)
    return hits[:limit]
