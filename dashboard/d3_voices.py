"""Voice catalog, dvoice-compatible selection, and local clone routes.

Routes: GET /voices, POST /selected, POST /clone.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from typing import Optional

_CLONE_MAX_AUDIO_BYTES = 8 * 1024 * 1024
_CLONE_MAX_SECONDS = 120.0
_CLONE_TRANSCRIPT_MAX = 1000


def _ffprobe_duration(path: str) -> Optional[float]:
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path],
            capture_output=True, timeout=30)
        if proc.returncode != 0:
            return None
        return float(proc.stdout.decode("utf-8", "replace").strip() or "nan")
    except Exception:
        return None


def setup(router, C) -> None:
    @router.get("/voices")
    def get_voices() -> dict:
        voices = C._scan_voices()
        selected = C._current_selection()
        current_id = selected.get("id") if selected.get("mode") == "voice" else None
        for v in voices:
            v["current"] = v["id"] == current_id
        return {"ok": True, "voices": voices, "selected": selected,
                "count": len(voices), "roots": C._voice_roots()}

    @router.get("/sample_voice")
    def get_sample_voice(id: str) -> dict:
        """Serve the ORIGINAL reference clip of a voice (the ♪ row button) for
        plain playback without synthesis. Always returns WAV: the app's audio
        element failed silently on MP3 blobs while the WAV preview path plays
        fine — so transcode via ffmpeg (44.1kHz mono, small payload)."""
        vid = (id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", vid):
            return {"ok": False, "kind": "bad_request", "message": f"invalid voice id: {vid!r}"}
        voice = next((v for v in C._scan_voices() if v["id"] == vid), None)
        if voice is None:
            return {"ok": False, "kind": "not_found", "message": f"voice '{vid}' not found"}
        audio_path = voice.get("audio") or ""
        if not audio_path or not os.path.isfile(audio_path):
            return {"ok": False, "kind": "not_found", "message": "reference audio file missing"}
        ext = os.path.splitext(audio_path)[1].lower()
        if ext != ".wav":
            ffmpeg = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
            if not ffmpeg:
                return {"ok": False, "kind": "io",
                        "message": "ffmpeg not found — cannot transcode the sample to wav"}
            tmpdir = tempfile.mkdtemp(prefix="d3-sample-")
            try:
                wav_path = os.path.join(tmpdir, "sample.wav")
                proc = subprocess.run(
                    [ffmpeg, "-y", "-v", "error", "-i", audio_path,
                     "-ar", "44100", "-ac", "1", wav_path],
                    capture_output=True, timeout=60)
                if proc.returncode != 0 or not os.path.isfile(wav_path):
                    return {"ok": False, "kind": "bad_audio",
                            "message": "sample transcode failed: "
                                       + proc.stderr.decode("utf-8", "replace")[:200]}
                with open(wav_path, "rb") as fh:
                    blob = fh.read()
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)
        else:
            with open(audio_path, "rb") as fh:
                blob = fh.read()
        if len(blob) > 8 * 1024 * 1024:
            return {"ok": False, "kind": "bad_request", "message": "sample audio exceeds 8MB"}
        return {"ok": True, "audio_b64": base64.b64encode(blob).decode("ascii"),
                "mime": "audio/wav", "ext": ".wav", "title": voice.get("title") or vid}

    @router.post("/selected")
    def post_selected(payload: dict) -> dict:
        vid = str((payload or {}).get("id") or "").strip()
        if not vid:
            return {"ok": False, "kind": "bad_request", "message": "id is required (voice id or 'none')"}
        if vid.lower() == "none":
            C._write_state({"Mode": "none"})
            return {"ok": True, "selected": {"mode": "none"}}
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", vid):
            return {"ok": False, "kind": "bad_request", "message": f"invalid voice id: {vid!r}"}
        voice = next((v for v in C._scan_voices() if v["id"] == vid), None)
        if voice is None:
            return {"ok": False, "kind": "not_found",
                    "message": f"voice '{vid}' not found under {', '.join(C._voice_roots())}"}
        if not voice.get("transcript"):
            return {"ok": False, "kind": "incomplete_voice",
                    "message": f"voice '{voice['title']}' has no reference transcript (reference.txt)"}
        with open(voice["audio"], "rb") as fh:
            sha = hashlib.sha256(fh.read()).hexdigest()
        C._write_state({
            "Id": sha,
            "Name": vid,
            "Title": voice["title"],
            "Label": f"{voice['title']} [{voice['audio']}]",
            "Audio": voice["audio"],
            "Transcript": voice["transcript"],
        })
        return {"ok": True, "selected": {"mode": "voice", "id": vid, "title": voice["title"]}}

    @router.post("/clone")
    def post_clone(payload: dict) -> dict:
        """Create a reference voice from a user-supplied clip + transcript.

        Writes the standard voice-folder convention (``<root>/<id>/reference.mp3``
        + ``reference.txt`` + ``model.json`` + ``description.txt``) into the
        plugin's own storage (or ``clone_root``). Audio is normalized to
        44.1kHz mp3 via ffmpeg (reference clips preferably ≤30s)."""
        payload = payload or {}
        errors: list[str] = []
        title = str(payload.get("title") or "").strip()
        if not title or len(title) > 80:
            errors.append("title: required (1-80 chars)")
        transcript = str(payload.get("transcript") or "").strip()
        if not transcript or len(transcript) > _CLONE_TRANSCRIPT_MAX:
            errors.append(f"transcript: required (1-{_CLONE_TRANSCRIPT_MAX} chars)")
        description = str(payload.get("description") or "").strip()[:200]
        audio_b64 = payload.get("audio_b64")
        raw: Optional[bytes] = None
        if not isinstance(audio_b64, str) or not audio_b64:
            errors.append("audio_b64: required")
        else:
            try:
                raw = base64.b64decode(audio_b64, validate=True)
            except Exception:
                errors.append("audio_b64: not valid base64")
            if raw is not None and not raw:
                errors.append("audio: empty payload")
            if raw is not None and len(raw) > _CLONE_MAX_AUDIO_BYTES:
                errors.append(f"audio: exceeds {_CLONE_MAX_AUDIO_BYTES // (1024 * 1024)}MB")
        if errors:
            return {"ok": False, "kind": "validation", "message": "; ".join(errors)}

        root = C._clone_root()
        try:
            os.makedirs(root, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "kind": "io", "message": f"cannot create {root}: {exc}"}
        vid = uuid.uuid4().hex
        vdir = os.path.join(root, vid)
        tmpdir = tempfile.mkdtemp(prefix="d3-clone-")
        try:
            src = os.path.join(tmpdir, "source_audio")
            with open(src, "wb") as fh:
                fh.write(raw)
            dur = _ffprobe_duration(src)
            if dur is None or dur != dur:  # None, or nan
                return {"ok": False, "kind": "bad_audio",
                        "message": "cannot read the audio (ffprobe failed) — pick a valid audio file"}
            if dur > _CLONE_MAX_SECONDS:
                return {"ok": False, "kind": "bad_audio",
                        "message": f"audio is {dur:.0f}s — reference clips should be under "
                                   f"{_CLONE_MAX_SECONDS:.0f}s (prefer ≤30s)"}
            os.makedirs(vdir, exist_ok=False)
            ref_mp3 = os.path.join(vdir, "reference.mp3")
            proc = subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", src,
                 "-ar", "44100", "-codec:a", "libmp3lame", "-q:a", "4", ref_mp3],
                capture_output=True, timeout=120)
            if proc.returncode != 0 or not os.path.isfile(ref_mp3):
                shutil.rmtree(vdir, ignore_errors=True)
                return {"ok": False, "kind": "bad_audio",
                        "message": "ffmpeg conversion failed: "
                                   + proc.stderr.decode("utf-8", "replace")[:200]}
            with open(os.path.join(vdir, "reference.txt"), "wb") as fh:
                fh.write(transcript.encode("utf-8"))
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            model = {
                "id": vid, "title": title, "description": description,
                "tags": ["local", "clone"], "languages": [],
                "source": "local-clone", "author": "local", "state": "ready",
                "created_at": now, "updated_at": now,
            }
            with open(os.path.join(vdir, "model.json"), "wb") as fh:
                fh.write(json.dumps(model, ensure_ascii=False, indent=2).encode("utf-8"))
            desc_txt = (f"Name: {title}\nID: {vid}\nAuthor: local-clone\n\n"
                        f"Description:\n{description or '(none)'}\n\nTags: local, clone\n")
            with open(os.path.join(vdir, "description.txt"), "wb") as fh:
                fh.write(desc_txt.encode("utf-8"))

            selected = False
            if payload.get("select"):
                with open(ref_mp3, "rb") as fh:
                    sha = hashlib.sha256(fh.read()).hexdigest()
                C._write_state({
                    "Id": sha, "Name": vid, "Title": title,
                    "Label": f"{title} [{ref_mp3}]",
                    "Audio": ref_mp3,
                    "Transcript": os.path.join(vdir, "reference.txt"),
                })
                selected = True
            return {
                "ok": True, "selected": selected, "root": root,
                "duration_s": round(dur, 1),
                "voice": {"id": vid, "title": title, "description": description,
                          "tags": ["local", "clone"], "audio": ref_mp3,
                          "transcript": os.path.join(vdir, "reference.txt"),
                          "current": selected},
            }
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)