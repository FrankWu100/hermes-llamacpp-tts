"""Fish Audio cloud import routes: GET /cloud_model, GET /cloud_sample, POST /cloud_import.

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
import tempfile
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request

_FISH_MODEL_URL = "https://api.fish.audio/model/{id}"
_CLOUD_ID_RE = re.compile(r"^[a-f0-9]{32}$")
_SAMPLE_MAX_BYTES = 8 * 1024 * 1024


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


def _cloud_public_voice(vid: str):
    """Return verified public TTS metadata or a domain error."""
    try:
        voice = _cloud_fetch_model(vid)
    except Exception as exc:
        return None, _cloud_model_errors(exc)
    if not isinstance(voice, dict) or voice.get("_id") != vid or voice.get("type") != "tts":
        return None, {"ok": False, "kind": "api", "message": "unexpected voice metadata"}
    if voice.get("dmca_taken_down"):
        return None, {"ok": False, "kind": "takedown", "message": "this voice has been taken down"}
    if voice.get("visibility") != "public":
        return None, {"ok": False, "kind": "access", "message": "only public voices are available"}
    return voice, None


def _cloud_reference_sample(voice: dict):
    """Audition the same first usable reference that Import would save."""
    return next((s for s in voice.get("samples") or []
                 if s and s.get("audio") and str(s.get("text") or "").strip()), None)


def _cloud_download_sample(sample: dict, timeout=12):
    parsed = urllib.parse.urlparse(str(sample["audio"]))
    ext = os.path.splitext(parsed.path)[1].lower()
    if parsed.scheme != "https" or not parsed.hostname or ext not in (".wav", ".mp3"):
        raise ValueError("unsupported sample URL")
    req = urllib.request.Request(str(sample["audio"]))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        blob = resp.read(_SAMPLE_MAX_BYTES + 1)
    if len(blob) > _SAMPLE_MAX_BYTES or not _cloud_audio_header(blob, ext):
        raise ValueError("unexpected sample size or format")
    return blob, ext


def _cloud_audio_header(blob: bytes, ext: str) -> bool:
    if ext == ".wav":
        return blob[:4] == b"RIFF" and blob[8:12] == b"WAVE"
    return blob[:3] == b"ID3" or (len(blob) >= 2 and blob[0] == 255 and blob[1] & 224 == 224)


def _cloud_has_reference(folder: Path) -> bool:
    """Check the same audio preference and transcript used by the catalog."""
    try:
        audio = next((folder / name for name in ("reference.mp3", "reference.wav")
                      if (folder / name).is_file()), None)
        if audio is None or not (folder / "reference.txt").read_text(encoding="utf-8-sig").strip():
            return False
        with audio.open("rb") as fh:
            return _cloud_audio_header(fh.read(12), audio.suffix)
    except (OSError, ValueError):
        return False


def _cloud_has_metadata(folder: Path) -> bool:
    try:
        meta = json.loads((folder / "voice.json").read_text(encoding="utf-8-sig"))
        return (isinstance(meta, dict) and all(not meta.get(key) or
                isinstance(meta[key], (list, str, dict)) for key in ("tags", "languages")))
    except (OSError, ValueError):
        return False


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


def _cloud_publish_repair(C, folder: Path, staged: Path, replace: set[str], vid: str) -> None:
    """Install a repaired reference pair/metadata, preserving conflicting files.

    Keep backups inside the voice folder (not additional catalog voices). Linked
    or shared files are protected; a file-system failure rolls back the moves.
    """
    if not C._plain_path(folder, directory=True):
        raise ValueError("Voice folder is linked")
    conflicts = [folder / name for name in sorted(replace)
                 if os.path.lexists(folder / name)]
    owners = C._voice_file_owners()
    if any(not C._plain_path(path) or owners.get(path.resolve(), set()) - {vid}
           for path in conflicts):
        raise ValueError("Voice files are protected")
    backup = Path(tempfile.mkdtemp(prefix=".fish-import-backup-", dir=folder)) if conflicts else None
    moved, installed = [], []
    try:
        for path in conflicts:
            path.rename(backup / path.name)
            moved.append(path)
        for path in staged.iterdir():
            dest = folder / path.name
            if os.path.lexists(dest):
                raise FileExistsError(dest)
            path.rename(dest)
            installed.append(dest)
    except OSError:
        for path in installed:
            path.unlink()
        for path in moved:
            (backup / path.name).rename(path)
        if backup is not None:
            backup.rmdir()
        raise


def setup(router, C) -> None:
    @router.get("/cloud_model")
    def get_cloud_model(id: str) -> dict:
        vid = (id or "").strip().lower()
        if not _CLOUD_ID_RE.match(vid):
            return {"ok": False, "kind": "validation", "message": "id: 32 hex chars required"}
        voice, error = _cloud_public_voice(vid)
        if error:
            return error
        info = _cloud_sanitize_voice(vid, voice)
        info["local_reference_available"] = _cloud_has_reference(Path(C._clone_root()) / vid)
        return {"ok": True, "voice": info}

    @router.get("/cloud_sample")
    def get_cloud_sample(id: str) -> dict:
        """Play the public sample without importing it or exposing signed media URLs."""
        vid = (id or "").strip().lower()
        if not _CLOUD_ID_RE.fullmatch(vid):
            return {"ok": False, "kind": "validation", "message": "id: 32 hex chars required"}
        voice, error = _cloud_public_voice(vid)
        if error:
            return error
        sample = _cloud_reference_sample(voice)
        if not sample:
            return {"ok": False, "kind": "api", "message": "No audio sample with a transcript."}
        try:
            blob, _ = _cloud_download_sample(sample, timeout=8)
            return C._preview_wav(blob)
        except Exception:
            return {"ok": False, "kind": "download", "message": "Could not download or decode sample."}

    @router.post("/cloud_import")
    def post_cloud_import(payload: dict) -> dict:
        """Reuse complete local voices or repair incomplete imports safely."""
        payload = payload or {}
        vid = str(payload.get("id") or "").strip().lower()
        if not _CLOUD_ID_RE.match(vid):
            return {"ok": False, "kind": "validation", "message": "id: 32 hex chars required"}
        if payload.get("rights_acknowledged") is not True:
            return {"ok": False, "kind": "rights",
                    "message": "Confirm that you have the necessary rights and permissions before importing."}
        select = bool(payload.get("select"))
        voice, error = _cloud_public_voice(vid)
        if error:
            return error

        root = C._clone_root()
        folder = Path(root) / vid
        # A directory is not proof of import. Legacy or interrupted imports can
        # lack metadata, audio or the matching transcript.
        try:
            with C._STATE_LOCK:
                existed = os.path.lexists(folder)
                if existed and not folder.is_dir():
                    return {"ok": False, "kind": "io", "message": "Voice path is not a directory."}
                needs_reference = not _cloud_has_reference(folder)
                needs_metadata = not _cloud_has_metadata(folder)
                if needs_reference or needs_metadata:
                    os.makedirs(root, exist_ok=True)
                    with tempfile.TemporaryDirectory(prefix=".fish-import-", dir=root) as tmp:
                        staged = Path(tmp) / "voice"
                        staged.mkdir()
                        replace = set()
                        if needs_reference:
                            sample = _cloud_reference_sample(voice)
                            if not sample:
                                return {"ok": False, "kind": "api", "message": "No audio sample with a transcript."}
                            try:
                                blob, ext = _cloud_download_sample(sample)
                            except Exception:
                                # Never expose signed media URLs.
                                return {"ok": False, "kind": "download", "message": "Could not download sample."}
                            (staged / ("reference" + ext)).write_bytes(blob)
                            (staged / "reference.txt").write_text(str(sample["text"]).strip(), encoding="utf-8")
                            # Replace the *pair*, not just one missing half. The
                            # previous audio and transcript may not match the current sample.
                            replace.update(("reference.mp3", "reference.wav", "reference.txt"))
                        if needs_metadata:
                            _cloud_write_metadata(str(staged), vid, voice)
                            replace.add("voice.json")
                        if existed:
                            _cloud_publish_repair(C, folder, staged, replace, vid)
                        else:
                            staged.rename(folder)
                C._restore_voice(vid)
                verified = C._select_voice(vid, check_only=True)
                if not verified["ok"]:
                    return {"ok": False, "kind": "incomplete_voice",
                            "message": "Voice is not selectable after import. Check the reference files."}
                row = next(iter(C._scan_voices(vid)), None)
                if not row:
                    return {"ok": False, "kind": "incomplete_voice", "message": "Imported voice is missing from the library."}
                if select:
                    C._write_state({"voice_id": vid})
                repaired = existed and (needs_reference or needs_metadata)
                C._notify_change()
                return {
                    "ok": True, "already_exists": existed and not repaired, "repaired": repaired,
                    "selected": select, "root": root, "saved": int(needs_reference),
                    "voice": {"id": vid, "title": row["title"], "audio": row["audio"],
                              "transcript": row["transcript"], "selectable": True, "current": select},
                }
        except (OSError, ValueError, RuntimeError):
            return {"ok": False, "kind": "write",
                    "message": "Could not restore or save voice. Check existing files and permissions."}
