"""Fish Audio cloud import routes: GET /cloud_model, POST /cloud_import.

Flow parity with the legacy Get-FishVoice.ps1 convention: GET
https://api.fish.audio/model/<id> with a Bearer key, then download sample
audio from the signed HTTPS URLs WITHOUT the API token, verify magic bytes,
and write the standard voice-folder layout (reference.mp3/txt first,
sample-NN afterwards, sanitized metadata). Signed URLs and the API key never
leave the server side / never hit the logs.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

_FISH_MODEL_URL = "https://api.fish.audio/model/{id}"
_CLOUD_ID_RE = re.compile(r"^[a-f0-9]{32}$")
_CLOUD_MAX_SAMPLES = 8
_CLOUD_DEADLINE_S = 25.0  # stay under the 30s desktop bridge RPC cap


def _fish_api_key() -> str:
    """FISH_API_KEY from the process env, else parsed from the Hermes .env.

    User rule: keys live in .env, never in config.yaml, never logged."""
    key = os.environ.get("FISH_API_KEY", "").strip()
    if key:
        return key
    hermes_home = os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes")
    env_path = os.path.join(hermes_home, ".env")
    try:
        with open(env_path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("FISH_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _cloud_fetch_model(vid: str, api_key: str, timeout: float = 10.0) -> dict:
    req = urllib.request.Request(
        _FISH_MODEL_URL.format(id=vid),
        headers={"Authorization": "***" + api_key})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _cloud_model_errors(exc: Exception) -> dict:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 401:
            return {"ok": False, "kind": "auth",
                    "message": "Fish Audio rejected the API key (401) — check FISH_API_KEY"}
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
    author = info["author"]
    model = {
        "id": vid, "title": info["title"], "description": info["description"],
        "tags": info["tags"], "languages": info["languages"],
        "visibility": info["visibility"], "licensed": info["licensed"],
        "source": voice.get("source"), "author": author,
        "train_mode": voice.get("train_mode"), "state": info["state"],
        "created_at": voice.get("created_at"), "updated_at": voice.get("updated_at"),
        "url": info["url"],
        "samples": [
            {"title": s.get("title") or "", "text": s.get("text") or "",
             "task_id": s.get("task_id"), "audio_available": bool(s.get("audio"))}
            for s in (voice.get("samples") or []) if s
        ],
    }
    bom = "\ufeff"
    with open(os.path.join(vdir, "model.json"), "wb") as fh:
        fh.write((bom + json.dumps(model, ensure_ascii=False, indent=2)).encode("utf-8"))
    n_audio = sum(1 for s in model["samples"] if s["audio_available"])
    lines = [
        f"Name: {info['title']}", f"ID: {vid}", f"Author: {author}", f"URL: {info['url']}", "",
        "Description:", str(info["description"] or ""), "",
        f"Tags: {', '.join(info['tags'])}",
        f"Languages: {', '.join(info['languages'])}",
        f"Visibility: {info['visibility']}",
        f"Licensed flag: {info['licensed']}",
        f"Source: {voice.get('source')}",
        f"Training mode: {voice.get('train_mode')}",
        f"State: {info['state']}",
        f"Created: {voice.get('created_at')}",
        f"Updated: {voice.get('updated_at')}",
        f"Samples available: {n_audio}", "",
        "Samples are generated previews, not original training recordings.",
        "Public visibility does not establish permission for off-platform voice cloning.",
    ]
    if model["samples"]:
        lines += ["", "Sample details:"]
        for j, s in enumerate(model["samples"]):
            lines += ["", f"{j + 1}. {s['title']}",
                      f"Audio available: {s['audio_available']}",
                      "Transcript:", str(s["text"] or "")]
    with open(os.path.join(vdir, "description.txt"), "wb") as fh:
        fh.write(("\ufeff" + "\r\n".join(lines)).encode("utf-8"))


def setup(router, C) -> None:
    @router.get("/cloud_model")
    def get_cloud_model(id: str) -> dict:
        vid = (id or "").strip().lower()
        if not _CLOUD_ID_RE.match(vid):
            return {"ok": False, "kind": "validation", "message": "id: 32 hex chars required"}
        api_key = _fish_api_key()
        if not api_key:
            return {"ok": False, "kind": "no_key",
                    "message": "FISH_API_KEY not found (process env or Hermes .env)"}
        try:
            voice = _cloud_fetch_model(vid, api_key)
        except Exception as exc:
            return _cloud_model_errors(exc)
        if voice.get("_id") != vid or voice.get("type") != "tts":
            return {"ok": False, "kind": "api", "message": "unexpected voice metadata"}
        if voice.get("dmca_taken_down"):
            return {"ok": False, "kind": "takedown", "message": "this voice has been taken down"}
        return {"ok": True, "voice": _cloud_sanitize_voice(vid, voice)}

    @router.post("/cloud_import")
    def post_cloud_import(payload: dict) -> dict:
        """Download a Fish Audio voice's reference clip(s) into the plugin's
        voice storage. Existing folders are never overwritten (user rule:
        keep all existing voice recordings)."""
        payload = payload or {}
        vid = str(payload.get("id") or "").strip().lower()
        if not _CLOUD_ID_RE.match(vid):
            return {"ok": False, "kind": "validation", "message": "id: 32 hex chars required"}
        first_only = bool(payload.get("first_only", True))
        select = bool(payload.get("select"))
        api_key = _fish_api_key()
        if not api_key:
            return {"ok": False, "kind": "no_key",
                    "message": "FISH_API_KEY not found (process env or Hermes .env)"}
        try:
            voice = _cloud_fetch_model(vid, api_key)
        except Exception as exc:
            return _cloud_model_errors(exc)
        if voice.get("_id") != vid or voice.get("type") != "tts":
            return {"ok": False, "kind": "api", "message": "unexpected voice metadata"}
        if voice.get("dmca_taken_down"):
            return {"ok": False, "kind": "takedown", "message": "this voice has been taken down"}

        root = C._clone_root()
        vdir = os.path.join(root, vid)
        title = voice.get("title") or vid
        if os.path.isdir(vdir):
            return {"ok": True, "already_exists": True, "root": root,
                    "message": "already downloaded — existing files kept",
                    "voice": {"id": vid, "title": title}}
        try:
            os.makedirs(vdir, exist_ok=False)
        except OSError as exc:
            return {"ok": False, "kind": "io", "message": f"cannot create {vdir}: {exc}"}

        tmpdir = tempfile.mkdtemp(prefix="d3-cloud-")
        try:
            with_audio = [s for s in (voice.get("samples") or []) if s and s.get("audio")]
            if not with_audio:
                shutil.rmtree(vdir, ignore_errors=True)
                return {"ok": False, "kind": "api",
                        "message": "no downloadable samples for this voice"}
            to_dl = with_audio[:1] if first_only else with_audio[:_CLOUD_MAX_SAMPLES]
            deadline = time.monotonic() + _CLOUD_DEADLINE_S
            saved = failed = 0
            for i, sample in enumerate(to_dl):
                remaining = deadline - time.monotonic()
                if remaining < 2.0:
                    failed += len(to_dl) - i
                    break
                stem = "reference" if i == 0 else f"sample-{i + 1:02d}"
                try:
                    parsed = urllib.parse.urlparse(str(sample["audio"]))
                    if parsed.scheme != "https":
                        raise ValueError("sample URL must be https")
                    ext = os.path.splitext(parsed.path)[1].lower()
                    if ext not in (".mp3", ".wav"):
                        raise ValueError(f"unsupported sample format: {ext}")
                    req = urllib.request.Request(str(sample["audio"]))  # deliberately NO auth header
                    with urllib.request.urlopen(req, timeout=min(12.0, max(3.0, remaining - 1.0))) as resp:
                        blob = resp.read()
                    is_wav = blob[:4] == b"RIFF" and blob[8:12] == b"WAVE"
                    is_mp3 = (blob[:3] == b"ID3"
                              or (len(blob) >= 2 and blob[0] == 0xFF and (blob[1] & 0xE0) == 0xE0))
                    if (ext == ".wav" and not is_wav) or (ext == ".mp3" and not is_mp3):
                        raise ValueError("content does not match the expected audio format")
                    with open(os.path.join(vdir, stem + ext), "wb") as fh:
                        fh.write(blob)
                    text = str(sample.get("text") or "").strip()
                    if text:
                        with open(os.path.join(vdir, stem + ".txt"), "wb") as fh:
                            fh.write(("\ufeff" + text).encode("utf-8"))
                    saved += 1
                except Exception:
                    # never surface signed URLs or credentials in errors
                    failed += 1
            if saved == 0:
                shutil.rmtree(vdir, ignore_errors=True)
                return {"ok": False, "kind": "download",
                        "message": "sample download failed (signed URLs may have expired — retry)"}

            _cloud_write_metadata(vdir, vid, voice)

            ref_audio = next((os.path.join(vdir, n) for n in ("reference.mp3", "reference.wav")
                              if os.path.isfile(os.path.join(vdir, n))), None)
            ref_txt = os.path.join(vdir, "reference.txt") if os.path.isfile(
                os.path.join(vdir, "reference.txt")) else None
            selected = False
            if select and ref_audio:
                with open(ref_audio, "rb") as fh:
                    sha = hashlib.sha256(fh.read()).hexdigest()
                C._write_state({
                    "Id": sha, "Name": vid, "Title": title,
                    "Label": f"{title} [{ref_audio}]",
                    "Audio": ref_audio,
                    "Transcript": ref_txt,
                })
                selected = True
            return {
                "ok": True, "already_exists": False, "selected": selected, "root": root,
                "saved": saved, "failed": failed, "first_only": first_only,
                "voice": {"id": vid, "title": title, "audio": ref_audio,
                          "transcript": ref_txt, "current": selected},
                "warning": None if ref_txt else "reference transcript missing — add reference.txt before selecting",
            }
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)