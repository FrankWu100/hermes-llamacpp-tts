"""Drama-3 local voice UI backend — mounted at ``/api/plugins/drama3-local/``.

Serves the desktop plugin (``desktop/plugin.js``): voice catalog from the local
voice roots, dvoice-compatible selection switching, synthesis settings, router
health, and short preview synthesis through the drama3-local agent-side plugin
(loaded by file path, like the fish-audio dashboard backend).

Route contract: every response is HTTP 200 JSON with ``ok: true`` on success or
``{ok: false, kind, message}`` for domain errors, so the UI never has to parse
HTTP error bodies.

- GET  /status    provider + router health + current selection + settings
- GET  /voices    local voice catalog (id/title/description/tags from model.json)
- POST /selected  {"id": "<voice-id>" | "none"} → write selected-voice.json
- GET  /settings  effective ``tts.drama3-local`` values
- POST /settings  {"n_predict"?, "seed"?, "chunk_chars"?, "timeout"?,
                 "base_url"?, "model"?} → config.yaml
|- GET  /models    ?base_url=<override> → router /v1/models (id + load status)
|- POST /clone     {title, transcript, audio_b64, description?, select?}
│                  → new <voice-root>/<uuid-hex>/ voice folder (Fish-compatible)
|- GET  /cloud_model ?id=<32-hex> → sanitized Fish Audio metadata (no signed URLs)
|- POST /cloud_import {id, first_only?, select?} → download reference clip(s)
│                  from api.fish.audio into <voice-root>/<id>/ (Get-FishVoice.ps1 parity)
|- POST /preview   {"text"?, "voice_id"?} → {"audio_b64", "duration_s"}
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends

PLUGIN_NAME = "drama3-local"

ROOT = Path(__file__).resolve().parents[1]


async def _request_scope(profile: Optional[str] = None):
    """Enter Hermes's home + secret scope on older dashboards (fish-audio pattern)."""
    if hasattr(sys.modules.get("hermes_cli.web_server_dashboard"), "_plugin_route_secret_scope"):
        yield
        return
    try:
        from hermes_cli.web_server_profiles import _config_profile_scope
    except ImportError:
        yield
        return
    with _config_profile_scope(profile):
        yield


router = APIRouter(dependencies=[Depends(_request_scope)])

# ---------------------------------------------------------------- agent-side impl reuse

_IMPL = None
_IMPL_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()


def _impl():
    """Load the agent-side plugin module (drama3-local/__init__.py) once, privately."""
    global _IMPL
    if _IMPL is not None:
        return _IMPL
    with _IMPL_LOCK:
        if _IMPL is None:
            name = "drama3_local_dashboard_impl"
            spec = importlib.util.spec_from_file_location(name, ROOT / "__init__.py")
            if spec is None or spec.loader is None:
                raise RuntimeError(f"drama3-local: cannot load {ROOT / '__init__.py'}")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _IMPL = module
    return _IMPL


def _expand(path: str) -> str:
    return os.path.normpath(os.path.expanduser(os.path.expandvars(str(path))))


def _tts_cfg() -> dict:
    try:
        from hermes_cli.config import load_config
        cfg = load_config() or {}
    except Exception:
        cfg = {}
    tts = cfg.get("tts") if isinstance(cfg, dict) else None
    return tts if isinstance(tts, dict) else {}


def _drama3_cfg() -> dict:
    sec = _tts_cfg().get("drama3-local")
    return sec if isinstance(sec, dict) else {}


# ---------------------------------------------------------------- catalog / selection

def _voice_roots() -> list[str]:
    impl = _impl()
    roots = _drama3_cfg().get("voice_roots") or impl.DEFAULT_VOICE_ROOTS
    return [_expand(r) for r in roots if str(r).strip()]


def _scan_voices() -> list[dict]:
    voices: dict[str, dict] = {}
    for root in _voice_roots():
        if not os.path.isdir(root):
            continue
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for entry in entries:
            if entry in voices:
                continue
            d = os.path.join(root, entry)
            ref = os.path.join(d, "reference.mp3")
            if not os.path.isfile(ref):
                continue
            title, description, tags, languages = entry, "", [], []
            meta = os.path.join(d, "model.json")
            if os.path.isfile(meta):
                try:
                    with open(meta, "rb") as fh:
                        j = json.loads(fh.read().decode("utf-8-sig"))
                    title = str(j.get("title") or entry)
                    description = str(j.get("description") or "")[:200]
                    tags = [str(t) for t in (j.get("tags") or [])][:10]
                    languages = [str(x) for x in (j.get("languages") or [])][:6]
                except Exception:
                    pass
            transcript = os.path.join(d, "reference.txt")
            has_transcript = os.path.isfile(transcript)
            voices[entry] = {
                "id": entry, "title": title, "description": description,
                "tags": tags, "languages": languages,
                "audio": ref,
                "transcript": transcript if has_transcript else None,
            }
    return sorted(voices.values(), key=lambda v: (v["title"] or v["id"]).lower())


def _state_file() -> str:
    return _expand(_drama3_cfg().get("voice_state_file") or _impl().DEFAULT_STATE_FILE)


def _read_state() -> Optional[dict]:
    path = _state_file()
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as fh:
            state = json.loads(fh.read().decode("utf-8-sig"))
        return state if isinstance(state, dict) else None
    except Exception:
        return None


def _write_state(state: dict) -> None:
    path = _state_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.ui-tmp"
    with _STATE_LOCK:
        with open(tmp, "wb") as fh:
            fh.write(json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8"))
        os.replace(tmp, path)


def _current_selection() -> dict:
    state = _read_state()
    if state is None:
        return {"mode": "unknown"}
    if str(state.get("Mode", "")).lower() == "none":
        return {"mode": "none"}
    vid = str(state.get("Name") or state.get("Id") or "")
    return {"mode": "voice", "id": vid, "title": str(state.get("Title") or vid)}


# ---------------------------------------------------------------- settings

_SETTING_RANGES = {"n_predict": (512, 3072), "seed": (0, 4294967295), "chunk_chars": (40, 500)}
_SETTING_DEFAULTS = {"n_predict": 2048, "seed": 42, "chunk_chars": 200, "timeout": 300.0}
_SETTING_STR_MAX = {"base_url": 300, "model": 200}


def _effective_settings() -> dict:
    cfg = _drama3_cfg()
    out: dict[str, Any] = {}
    for key, default in _SETTING_DEFAULTS.items():
        raw = cfg.get(key)
        if isinstance(raw, bool) or raw is None:
            out[key] = default
        elif isinstance(raw, (int, float)):
            out[key] = int(raw) if key != "timeout" else float(raw)
        else:
            try:
                num = float(raw)
                out[key] = num if key == "timeout" else int(num)
            except (TypeError, ValueError):
                out[key] = default
    impl = _impl()
    out["base_url"] = str(cfg.get("base_url") or impl.DEFAULT_BASE_URL)
    out["model"] = str(cfg.get("model") or impl.DEFAULT_MODEL)
    return out


def _write_setting(key: str, value: Any) -> Optional[str]:
    from hermes_cli.config import set_config_value
    try:
        # set_config_value takes the string form and coerces to bool/int/float itself.
        set_config_value(f"tts.{PLUGIN_NAME}.{key}", str(value), force=True)
    except Exception as exc:
        return f"failed to write tts.{PLUGIN_NAME}.{key}: {exc}"
    return None


def _read_raw_drama3() -> Optional[dict]:
    """Ground truth for write verification: parse config.yaml straight from
    disk (bypasses any store cache). ``None`` = unreadable, so the caller
    skips verification instead of crying wolf; dict = ground truth."""
    try:
        from hermes_cli.config import get_config_path
        try:
            import hermes_yaml as yaml  # Hermes bundles its own YAML, not PyYAML
        except ImportError:
            import yaml
        with open(get_config_path(), "rb") as fh:
            raw = yaml.safe_load(fh.read().decode("utf-8")) or {}
        sec = ((raw.get("tts") or {}).get(PLUGIN_NAME)) or {}
        return sec if isinstance(sec, dict) else {}
    except Exception:
        return None


# ---------------------------------------------------------------- router health

def _probe_router(base_url: str, model: str) -> dict:
    base = base_url.rstrip("/")
    out = {"base_url": base, "online": False, "model": model, "model_state": ""}
    try:
        with urllib.request.urlopen(f"{base}/health", timeout=2) as resp:
            out["online"] = resp.status == 200
    except Exception:
        return out
    if not out["online"]:
        return out
    try:
        with urllib.request.urlopen(f"{base}/v1/models", timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        for item in (data.get("data") or []):
            if str(item.get("id")) == model:
                out["model_state"] = str((item.get("status") or {}).get("value") or "")
                break
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- routes

@router.get("/status")
def get_status() -> dict:
    tts = _tts_cfg()
    provider = str(tts.get("provider") or "")
    settings = _effective_settings()
    return {
        "ok": True,
        "provider": provider,
        "provider_is_drama3": provider == PLUGIN_NAME,
        "router": _probe_router(settings["base_url"], settings["model"]),
        "selected": _current_selection(),
        "settings": settings,
    }


@router.get("/voices")
def get_voices() -> dict:
    voices = _scan_voices()
    selected = _current_selection()
    current_id = selected.get("id") if selected.get("mode") == "voice" else None
    for v in voices:
        v["current"] = v["id"] == current_id
    return {"ok": True, "voices": voices, "selected": selected, "count": len(voices)}


@router.post("/selected")
def post_selected(payload: dict) -> dict:
    vid = str((payload or {}).get("id") or "").strip()
    if not vid:
        return {"ok": False, "kind": "bad_request", "message": "id is required (voice id or 'none')"}
    if vid.lower() == "none":
        _write_state({"Mode": "none"})
        return {"ok": True, "selected": {"mode": "none"}}
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", vid):
        return {"ok": False, "kind": "bad_request", "message": f"invalid voice id: {vid!r}"}
    voice = next((v for v in _scan_voices() if v["id"] == vid), None)
    if voice is None:
        return {"ok": False, "kind": "not_found",
                "message": f"voice '{vid}' not found under {', '.join(_voice_roots())}"}
    if not voice.get("transcript"):
        return {"ok": False, "kind": "incomplete_voice",
                "message": f"voice '{voice['title']}' has no reference transcript (reference.txt)"}
    with open(voice["audio"], "rb") as fh:
        sha = hashlib.sha256(fh.read()).hexdigest()
    _write_state({
        "Id": sha,
        "Name": vid,
        "Title": voice["title"],
        "Label": f"{voice['title']} [{voice['audio']}]",
        "Audio": voice["audio"],
        "Transcript": voice["transcript"],
    })
    return {"ok": True, "selected": {"mode": "voice", "id": vid, "title": voice["title"]}}


@router.get("/settings")
def get_settings() -> dict:
    return {"ok": True, "settings": _effective_settings()}


@router.post("/settings")
def post_settings(payload: dict) -> dict:
    payload = payload or {}
    errors = []
    for key, (lo, hi) in _SETTING_RANGES.items():
        if key not in payload:
            continue
        raw = payload[key]
        try:
            value = int(raw)
        except (TypeError, ValueError):
            errors.append(f"{key}: expected an integer")
            continue
        if not lo <= value <= hi:
            errors.append(f"{key}: {value} out of range ({lo}..{hi})")
            continue
        err = _write_setting(key, value)
        if err:
            errors.append(err)
    if "timeout" in payload:
        try:
            value = float(payload["timeout"])
        except (TypeError, ValueError):
            errors.append("timeout: expected a number")
        else:
            if not 10 <= value <= 3600:
                errors.append(f"timeout: {value} out of range (10..3600)")
            else:
                err = _write_setting("timeout", value)
                if err:
                    errors.append(err)
    for key in ("base_url", "model"):
        if key not in payload:
            continue
        value = str(payload[key] or "").strip()
        if not value or len(value) > _SETTING_STR_MAX[key] or re.search(r"\s", value):
            errors.append(f"{key}: invalid value")
            continue
        if key == "base_url" and not re.fullmatch(r"https?://\S+", value):
            errors.append("base_url: must start with http:// or https://")
            continue
        err = _write_setting(key, value)
        if err:
            errors.append(err)
    # Verify the writes actually landed on disk: a silent no-op (managed-mode
    # return, scope mismatch, lock refusal) must surface as an error instead of
    # a fake-success toast with values that snap back on the next refetch.
    # Unreadable config → skip verification rather than emit false errors.
    if not errors:
        on_disk = _read_raw_drama3()
        if on_disk is not None:
            numeric = set(_SETTING_RANGES) | {"timeout"}
            for key, want in payload.items():
                if key not in numeric and key not in ("base_url", "model"):
                    continue
                got = on_disk.get(key)
                if key in numeric:
                    try:
                        want_v = float(want)
                    except (TypeError, ValueError):
                        continue
                    try:
                        got_v = float(got) if got is not None else None
                    except (TypeError, ValueError):
                        got_v = None
                    if got_v is None or abs(got_v - want_v) > 1e-9:
                        errors.append(f"{key}: not persisted on disk (want {want_v:g}, disk has {got!r})")
                else:
                    want_s = str(want).strip()
                    if str(got or "") != want_s:
                        errors.append(f"{key}: not persisted on disk (want {want_s!r}, disk has {got!r})")
    if errors:
        return {"ok": False, "kind": "validation", "message": "; ".join(errors),
                "settings": _effective_settings()}
    return {"ok": True, "settings": _effective_settings()}


@router.get("/models")
def get_models(base_url: Optional[str] = None) -> dict:
    """Router model list for the model picker. ``?base_url=`` overrides the
    configured node (the dialog's Test button probes a draft URL)."""
    base = str(base_url or _effective_settings()["base_url"] or "").strip().rstrip("/")
    if not base or not re.fullmatch(r"https?://\S+", base):
        return {"ok": False, "kind": "bad_request", "message": f"invalid base_url: {base!r}"}
    out: dict[str, Any] = {"ok": True, "base_url": base, "online": False, "models": []}
    try:
        with urllib.request.urlopen(f"{base}/v1/models", timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        out["online"] = True
        for item in (data.get("data") or []):
            mid = str(item.get("id") or "").strip()
            if not mid:
                continue
            status = item.get("status")
            state = str((status or {}).get("value") or "") if isinstance(status, dict) else ""
            arch = item.get("architecture") or {}
            mods = set(arch.get("input_modalities") or []) | set(arch.get("output_modalities") or [])
            out["models"].append({"id": mid, "status": state, "audio": "audio" in mods})
    except Exception as exc:  # noqa: BLE001 - offline node is a normal state
        out["message"] = str(exc)[:200]
    return out


# ---------------------------------------------------------------- clone

_CLONE_MAX_AUDIO_BYTES = 8 * 1024 * 1024
_CLONE_MAX_SECONDS = 120.0
_CLONE_TRANSCRIPT_MAX = 1000


def _clone_root() -> str:
    """Where cloned voices land: ``tts.drama3-local.clone_root`` if set, else
    the first configured voice root (the shared ~/voices the other tools read)."""
    cfg_root = str(_drama3_cfg().get("clone_root") or "").strip()
    if cfg_root:
        return _expand(cfg_root)
    roots = _voice_roots()
    return roots[0] if roots else _expand("~/voices")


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


@router.post("/clone")
def post_clone(payload: dict) -> dict:
    """Create a reference voice from a user-supplied clip + transcript.

    Writes the Fish-folder convention (``<root>/<id>/reference.mp3`` +
    ``reference.txt`` + ``model.json`` + ``description.txt``) so dvoice,
    VoiceManager, Hermes-TTS.ps1 and this dialog all see the new voice.
    Audio is normalized to 44.1kHz mp3 via ffmpeg (reference clips are
    preferably ≤30s per the Drama3 README)."""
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

    root = _clone_root()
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
            _write_state({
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


# ------------------------------------------------- cloud import (Fish Audio)
# Mirrors Documents/Voice/Get-FishVoice.ps1: GET https://api.fish.audio/model/<id>
# with a Bearer key, then download sample audio from the signed HTTPS URLs
# WITHOUT the API token, verify magic bytes, and write the same folder layout
# (reference.mp3/txt first, sample-NN afterwards, sanitized metadata). Signed
# URLs and the API key never leave the server side / never hit the logs.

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


@router.post("/cloud_import")
def post_cloud_import(payload: dict) -> dict:
    """Download a Fish Audio voice's reference clip(s) into the local voice
    roots — same layout Get-FishVoice.ps1 produces, so dvoice / VoiceManager /
    Hermes-TTS.ps1 / this dialog all see it. Existing folders are never
    overwritten (user rule: keep all existing voice recordings)."""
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

    root = _clone_root()  # first voice root (~/voices) or tts.drama3-local.clone_root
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
            _write_state({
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


# ------------------------------------------------------- preview jobs (async)
# The desktop bridge cuts a single RPC at 30s; a cold synthesis (model waking
# from sleep) runs longer. /preview therefore starts a background job and the
# UI polls /preview_job — every individual call stays well under the limit.

_JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.Lock()
_JOB_TTL_SECONDS = 600
_MAX_RUNNING_JOBS = 4


def _prune_jobs() -> None:
    now = time.time()
    with _JOBS_LOCK:
        for jid in [k for k, v in _JOBS.items() if now - v["created"] > _JOB_TTL_SECONDS]:
            _JOBS.pop(jid, None)


def _run_preview_job(jid: str, text: str, voice_id: Optional[str]) -> None:
    impl = _impl()
    provider = impl.Drama3LocalTTSProvider()
    tmpdir = tempfile.mkdtemp(prefix="d3-preview-")
    out_path = os.path.join(tmpdir, "preview.wav")
    try:
        provider.synthesize(text, out_path, format="wav", voice=voice_id)
        with open(out_path, "rb") as fh:
            audio = fh.read()
        _, pcm, byte_rate = impl._wav_pcm(audio)
        with _JOBS_LOCK:
            _JOBS[jid].update(
                state="done",
                audio_b64=base64.b64encode(audio).decode("ascii"),
                duration_s=round(len(pcm) / byte_rate, 2),
            )
    except Exception as exc:  # noqa: BLE001 - job must never die silently
        with _JOBS_LOCK:
            _JOBS[jid].update(state="error", message=str(exc)[:400])
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


@router.post("/preview")
def post_preview(payload: dict) -> dict:
    payload = payload or {}
    text = str(payload.get("text") or "").strip() or "哈囉,這是本地 Drama-3 的語音測試。"
    text = text[:200]
    voice_id = payload.get("voice_id")
    voice_id = str(voice_id).strip() if voice_id is not None else None
    if voice_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", voice_id):
        if voice_id.lower() != "none":
            return {"ok": False, "kind": "bad_request", "message": f"invalid voice_id: {voice_id!r}"}
    _prune_jobs()
    with _JOBS_LOCK:
        running = sum(1 for v in _JOBS.values() if v["state"] == "running")
        if running >= _MAX_RUNNING_JOBS:
            return {"ok": False, "kind": "busy", "message": f"{running} previews already running"}
        jid = uuid.uuid4().hex[:12]
        _JOBS[jid] = {
            "state": "running",
            "created": time.time(),
            "text": text,
            "voice_id": voice_id or "current",
        }
    threading.Thread(target=_run_preview_job, args=(jid, text, voice_id), daemon=True).start()
    return {"ok": True, "job": jid, "state": "running"}


@router.get("/preview_job")
def get_preview_job(id: str) -> dict:
    with _JOBS_LOCK:
        job = _JOBS.get(id)
        job = dict(job) if job else None
    if job is None:
        return {"ok": False, "kind": "not_found", "message": "unknown or expired job id"}
    if job["state"] == "running":
        return {"ok": True, "state": "running", "elapsed_s": round(time.time() - job["created"], 1)}
    if job["state"] == "done":
        return {
            "ok": True,
            "state": "done",
            "audio_b64": job["audio_b64"],
            "duration_s": job["duration_s"],
            "text": job["text"],
            "voice_id": job["voice_id"],
        }
    return {"ok": False, "kind": "synth_failed", "message": job.get("message", "synthesis failed")}
