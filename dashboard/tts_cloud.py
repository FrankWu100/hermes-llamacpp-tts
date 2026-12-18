"""Fish Audio cloud import routes: GET /cloud_model, POST /cloud_import.

Fetch public Fish Audio voice metadata anonymously, then download generated
preview audio from the returned signed HTTPS URLs. Verify magic bytes and
require explicit rights acknowledgement before import, and write the standard
voice-folder layout (one reference clip, its transcript and metadata). Signed URLs stay server-side
and are never logged or persisted.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request

_FISH_MODEL_URL = "https://api.fish.audio/model/{id}"
_CLOUD_ID_RE = re.compile(r"^[a-f0-9]{32}$")


def _cloud_fetch_model(vid: str, timeout: float = 10.0) -> dict:
    req = urllib.request.Request(_FISH_MODEL_URL.format(id=vid))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _cloud_model_errors(exc: Exception) -> dict:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (401, 403):
            return {"ok": False, "kind": "access",
                    "message": f"Fish Audio voice is not publicly accessible (HTTP {exc.code})"}
        return {"ok": False, "kind": "api", "message": f"api.fish.audio HTTP {exc.code}"}
    return {"ok": False, "kind": "network",
            "message": f"cannot reach api.fish.audio: {getattr(exc, 'reason', exc)}"}


def _cloud_sanitize_voice(vid: str, voice: dict) -> dict:
    """UI-safe metadata: titles/description/sample texts, NO signed URLs."""
    return {
        "id": vid,
        "title": voice.get("title") or "",
        "description": voice.get("description") or "",
        "author": ((voice.get("author") or {}).get("nickname") or ""),
        "tags": [t for t in (voice.get("tags") or []) if t],
        "languages": [l for l in (voice.get("languages") or []) if l],
        "visibility": voice.get("visibility"),
        "licensed": voice.get("licensed"),
        "state": voice.get("state"),
        "url": f"https://fish.audio/m/{vid}/",
        "samples": [
            {"title": s.get("title") or "", "text": s.get("text") or "",
             "audio_available": bool(s.get("audio"))}
            for s in (voice.get("samples") or []) if s
        ],
    }


def _cloud_write_metadata(vdir: str, vid: str, voice: dict) -> None:
    info = _cloud_sanitize_voice(vid, voice)
    metadata = {
        "id": vid, "title": info["title"], "description": info["description"],
        "tags": info["tags"], "languages": info["languages"],
        "source": {"type": "fish.audio", "id": vid, "url": info["url"],
                   "author": info["author"], "licensed": info["licensed"]},
        "license": "unknown",
        "rights_acknowledged": True,
        "imported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    with open(os.path.join(vdir, "voice.json"), "w", encoding="utf-8") as fh:
        json.dump(metadata, fh, ensure_ascii=False, indent=2)


def setup(router, C) -> None:
    @router.get("/cloud_model")
    def get_cloud_model(id: str) -> dict:
        vid = (id or "").strip().lower()
        if not _CLOUD_ID_RE.match(vid):
            return {"ok": False, "kind": "validation", "message": "id: 32 hex chars required"}
        try:
            voice = _cloud_fetch_model(vid)
        except Exception as exc:
            return _cloud_model_errors(exc)
        if voice.get("_id") != vid or voice.get("type") != "tts":
            return {"ok": False, "kind": "api", "message": "unexpected voice metadata"}
        if voice.get("dmca_taken_down"):
            return {"ok": False, "kind": "takedown", "message": "this voice has been taken down"}
        if voice.get("visibility") != "public":
            return {"ok": False, "kind": "access", "message": "only public voices can be imported"}
        return {"ok": True, "voice": _cloud_sanitize_voice(vid, voice)}

    @router.post("/cloud_import")
    def post_cloud_import(payload: dict) -> dict:
        """Import one public preview and transcript without overwriting a voice."""
        payload = payload or {}
        vid = str(payload.get("id") or "").strip().lower()
        if not _CLOUD_ID_RE.match(vid):
            return {"ok": False, "kind": "validation", "message": "id: 32 hex chars required"}
        if payload.get("rights_acknowledged") is not True:
            return {"ok": False, "kind": "rights",
                    "message": "Confirm that you have the necessary rights and permissions before importing."}
        select = bool(payload.get("select"))
        try:
            voice = _cloud_fetch_model(vid)
        except Exception as exc:
            return _cloud_model_errors(exc)
        if voice.get("_id") != vid or voice.get("type") != "tts":
            return {"ok": False, "kind": "api", "message": "unexpected voice metadata"}
        if voice.get("dmca_taken_down"):
            return {"ok": False, "kind": "takedown", "message": "this voice has been taken down"}
        if voice.get("visibility") != "public":
            return {"ok": False, "kind": "access", "message": "only public voices can be imported"}

        root = C._clone_root()
        vdir = os.path.join(root, vid)
        title = voice.get("title") or vid
        if os.path.isdir(vdir):
            try:
                C._restore_voice(vid)
            except (OSError, ValueError):
                return {"ok": False, "kind": "write", "message": "Could not restore voice. Check the existing files."}
            return {"ok": True, "already_exists": True, "root": root,
                    "message": "already downloaded — existing files kept",
                    "voice": {"id": vid, "title": title}}
        try:
            os.makedirs(vdir, exist_ok=False)
        except OSError as exc:
            return {"ok": False, "kind": "io", "message": f"cannot create {vdir}: {exc}"}

        sample = next((s for s in voice.get("samples") or []
                       if s and s.get("audio") and str(s.get("text") or "").strip()), None)
        if not sample:
            shutil.rmtree(vdir, ignore_errors=True)
            return {"ok": False, "kind": "api", "message": "No audio sample with a transcript."}
        try:
            parsed = urllib.parse.urlparse(str(sample["audio"]))
            ext = os.path.splitext(parsed.path)[1].lower()
            if parsed.scheme != "https" or ext not in (".wav", ".mp3"):
                raise ValueError("unsupported sample URL")
            req = urllib.request.Request(str(sample["audio"]))
            with urllib.request.urlopen(req, timeout=12) as resp:
                blob = resp.read()
            is_wav = blob[:4] == b"RIFF" and blob[8:12] == b"WAVE"
            is_mp3 = blob[:3] == b"ID3" or (len(blob) >= 2 and blob[0] == 255 and blob[1] & 224 == 224)
            if not (is_wav if ext == ".wav" else is_mp3):
                raise ValueError("unexpected sample format")
            ref_audio = os.path.join(vdir, "reference" + ext)
            ref_txt = os.path.join(vdir, "reference.txt")
            with open(ref_audio, "wb") as fh:
                fh.write(blob)
            with open(ref_txt, "w", encoding="utf-8") as fh:
                fh.write(str(sample["text"]).strip())
            _cloud_write_metadata(vdir, vid, voice)
            C._restore_voice(vid)
            if select:
                C._write_state({"voice_id": vid})
        except Exception:
            # Do not expose signed URLs in error messages.
            shutil.rmtree(vdir, ignore_errors=True)
            return {"ok": False, "kind": "download", "message": "Could not download or save sample."}
        return {
            "ok": True, "already_exists": False, "selected": select, "root": root, "saved": 1,
            "voice": {"id": vid, "title": title, "audio": ref_audio,
                      "transcript": ref_txt, "current": select},
        }
