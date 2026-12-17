"""Shared helpers for the llamacpp-tts dashboard backend.

Loaded by ``plugin_api.py`` through importlib under the tracked name
``hermes_dashboard_plugin_llamacpp-tts_tts_common`` — the modern Hermes remount
(``hermes_cli.web_server_plugin_remount``) pops every module with that prefix
whose file lives in the dashboard directory, so a supported native remount
re-imports fresh code. Never import these siblings by bare name (sys.path):
untracked copies would keep serving stale code after a remount.
"""

from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
from pathlib import Path
from typing import Any, Optional

PLUGIN_NAME = "llamacpp-tts"
# Embedded in the actual loaded code (do not read the installed manifest).
RUNTIME_REVISION = "0.3.8"
_LOADED_AT = time.time()
_CONFIG_WRITER = "not_used"


def _runtime_info(role: str) -> dict:
    return {"role": role, "revision": RUNTIME_REVISION, "pid": os.getpid(),
            "loaded_at": _LOADED_AT, "config_writer": _CONFIG_WRITER}


def _note_config_writer(kind: str) -> None:
    global _CONFIG_WRITER
    if kind != _CONFIG_WRITER:
        _CONFIG_WRITER = kind
        logging.getLogger("llamacpp_tts").info(
            "TTS config writer selected: revision=%s pid=%s writer=%s",
            RUNTIME_REVISION, os.getpid(), kind)

ROOT = Path(__file__).resolve().parents[1]

# ------------------------------------------------------------- agent-side impl reuse

_IMPL = None
_IMPL_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()


def _impl():
    """Load the agent-side plugin module (llamacpp-tts/__init__.py) once, privately."""
    global _IMPL
    if _IMPL is not None:
        return _IMPL
    with _IMPL_LOCK:
        if _IMPL is None:
            name = "llamacpp_tts_dashboard_impl"
            spec = importlib.util.spec_from_file_location(name, ROOT / "__init__.py")
            if spec is None or spec.loader is None:
                raise RuntimeError(f"llamacpp-tts: cannot load {ROOT / '__init__.py'}")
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


def _llamacpp_cfg() -> dict:
    sec = _tts_cfg().get("llamacpp-tts")
    return sec if isinstance(sec, dict) else {}


# ------------------------------------------------------------- catalog / selection

def _voice_roots() -> list[str]:
    return _impl()._voice_roots(_llamacpp_cfg())


def _clone_root() -> str:
    return _voice_roots()[0]


def _scan_voices(voice_id=None) -> list[dict]:
    return _impl()._catalog(_llamacpp_cfg(), voice_id)


def _state_file() -> str:
    return _impl()._state_file()


def _read_state() -> Optional[dict]:
    try:
        with open(_state_file(), "rb") as fh:
            state = json.loads(fh.read().decode("utf-8-sig"))
    except FileNotFoundError:
        return None
    if (not isinstance(state, dict) or "voice_id" not in state
            or (state["voice_id"] is not None and not isinstance(state["voice_id"], str))):
        raise ValueError("Invalid voice selection state")
    return state


def _notify_change() -> None:
    """Tell Desktop to re-read its own profile after a successful write."""
    try:
        from hermes_cli.plugin_events import broadcast_plugin_event
    except ImportError:
        return  # Older Hermes or an agent-only installation.
    try:
        broadcast_plugin_event(PLUGIN_NAME, "settings.changed", {})
    except Exception:
        # A notification is best effort; a disconnected client cannot undo a saved change.
        logging.getLogger("llamacpp_tts").debug("Desktop change notification unavailable", exc_info=True)


def _atomic_json(path, value: dict) -> None:
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(path), delete=False) as fh:
            tmp = Path(fh.name)
            fh.write(json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _write_state(state: dict) -> None:
    path = _state_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _STATE_LOCK:
        _atomic_json(path, state)
    _notify_change()


_VOICE_EDIT_LIMITS = {"custom_name": 80, "custom_note": 500}
_VOICE_METADATA_FIELDS = ("id", "title", "description", "original_title",
                          "original_description", "custom_name", "custom_note")


def _edit_voice(payload: dict) -> dict:
    """Edit only display metadata on a catalog voice; never replace its source or selection."""
    fields = _VOICE_EDIT_LIMITS.keys()
    if (not isinstance(payload, dict) or payload.keys() - (fields | {"id"})
            or not payload.keys() & fields):
        return {"ok": False, "kind": "validation", "message": "Provide a voice ID and custom_name or custom_note."}
    vid = payload.get("id")
    if not isinstance(vid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", vid) or vid.lower() == "none":
        return {"ok": False, "kind": "validation", "message": "Choose a local reference voice."}
    changes = {}
    for key in payload.keys() & fields:
        value = payload[key]
        if not isinstance(value, str) or len(value.strip()) > _VOICE_EDIT_LIMITS[key]:
            return {"ok": False, "kind": "validation", "message": f"Invalid {key} (max {_VOICE_EDIT_LIMITS[key]} characters)."}
        changes[key] = value.strip()
    try:
        with _STATE_LOCK:
            row = next(iter(_scan_voices(vid)), None)
            if not row:
                return {"ok": False, "kind": "not_found", "message": "Unknown voice ID."}
            path = Path(row["audio"]).parent / "voice.json"
            meta = json.loads(path.read_text(encoding="utf-8-sig"))
            for key, value in changes.items():
                if value:
                    meta[key] = value
                else:
                    meta.pop(key, None)
            _atomic_json(path, meta)
            saved = next(iter(_scan_voices(vid)), None)
    except (OSError, ValueError, TypeError, AttributeError):
        return {"ok": False, "kind": "write", "message": "Could not save voice metadata."}
    if saved is None or any(saved[k] != v for k, v in changes.items()):
        return {"ok": False, "kind": "write", "message": "Could not verify saved voice metadata."}
    _notify_change()
    return {"ok": True, "voice": {k: saved[k] for k in _VOICE_METADATA_FIELDS}}


def _select_voice(vid: str, *, check_only=False) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", vid):
        return {"ok": False, "kind": "bad_request", "message": "Invalid voice ID"}
    selected = {"mode": "none"}
    if vid.lower() != "none":
        row = next((v for v in _scan_voices() if v["id"] == vid), None)
        if not row:
            return {"ok": False, "kind": "not_found", "message": "Unknown voice ID"}
        if not row["transcript"] or not _impl()._read_transcript(row["transcript"]):
            return {"ok": False, "kind": "incomplete_voice", "message": "Missing reference transcript"}
        selected = {"mode": "voice", "id": vid, "title": row["title"]}
    if not check_only:
        _write_state({"voice_id": selected.get("id")})
        if _read_state() != {"voice_id": selected.get("id")}:
            return {"ok": False, "kind": "write", "message": "Voice selection did not persist."}
    return {"ok": True, "selected": selected}


def _current_selection() -> dict:
    state = _read_state()
    vid = (state or {}).get("voice_id")
    if not vid:
        return {"mode": "none"}
    title = next((v["title"] for v in _scan_voices(vid)), vid)
    return {"mode": "voice", "id": vid, "title": title}


def _selection_snapshot() -> dict:
    """Read the current profile's persisted selection without contacting the API node."""
    return {"ok": True, "selected": _current_selection(),
            "selection_file": str(Path(_state_file()).resolve())}


# ------------------------------------------------------------- settings

_SETTING_RANGES = {"n_predict": (512, 3072), "seed": (0, 4294967295), "chunk_chars": (40, 500)}
_SETTING_DEFAULTS = {"n_predict": 2048, "seed": 42, "chunk_chars": 200, "timeout": 300.0}
_SETTING_STR_MAX = {"base_url": 300, "model": 200}


def _effective_settings() -> dict:
    cfg = _llamacpp_cfg()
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
    out["profile"] = impl._model_profile(out["model"], cfg)
    return out


def _write_config_patch(changes: dict) -> None:
    """Use Hermes' native writer; legacy compatibility is isolated here."""
    keys = {f"tts.{PLUGIN_NAME}.{k}": v for k, v in changes.items()}
    module_name = "hermes_cli.config_store"
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name != module_name:
            raise  # A missing dependency in a present module is not a legacy API.
        module = None
    store = getattr(module, "ConfigStore", None)
    if callable(getattr(store, "active", None)) and callable(getattr(store, "patch_keys", None)):
        _note_config_writer("modern")
        store.active().patch_keys(set_keys=keys)
        return  # Never retry a modern write failure using the legacy API.

    # Hermes 0.23.4: use its native merge, preserve explicit keys and preflight
    # the same managed/remote locks as its config-set command before any write.
    from hermes_cli.config import _exit_if_key_managed, save_config
    _note_config_writer("legacy")
    for key in keys:
        _exit_if_key_managed(key, "set")
    save_config({"tts": {PLUGIN_NAME: changes}}, merge_existing=True,
                preserve_keys={tuple(key.split(".")) for key in keys})


def _save_settings(patch: dict) -> dict:
    """Validate the entire patch before persisting it in one Hermes config update."""

    changes = {}
    for key, value in patch.items():
        if key in _SETTING_STR_MAX:
            valid = (isinstance(value, str) and 0 < len(value) <= _SETTING_STR_MAX[key]
                     and not re.search(r"\s", value))
            if valid and key == "base_url":
                valid = bool(re.fullmatch(r"https?://[^\s?#]+", value))
        elif key in _SETTING_RANGES:
            lo, hi = _SETTING_RANGES[key]
            valid = type(value) is int and lo <= value <= hi
        elif key == "timeout":
            valid = type(value) in (int, float) and 10 <= value <= 3600
        else:
            valid = False
        if not valid:
            return {"ok": False, "kind": "validation", "message": f"Invalid setting: {key}"}
        changes[key] = value
    if changes:
        log = logging.getLogger("llamacpp_tts")
        try:
            _write_config_patch(changes)
        except (Exception, SystemExit) as exc:
            # Record the failing type and stack, not exception values that may
            # contain credentials or raw YAML. Both Desktop and tools use this.
            log.error("TTS settings write failed (%s)\n%s", type(exc).__name__,
                      "".join(traceback.format_tb(exc.__traceback__)))
            return {"ok": False, "kind": "write", "message": "Unable to update Hermes settings."}
        saved = _read_raw_llamacpp()
        if saved is None or any(saved.get(k) != v for k, v in changes.items()):
            log.error("TTS settings write could not be verified")
            return {"ok": False, "kind": "write", "message": "Could not verify saved settings. Check status."}
        _notify_change()
    return {"ok": True, "settings": _effective_settings()}


def _read_raw_llamacpp() -> Optional[dict]:
    """Ground truth for write verification: parse config.yaml straight from
    disk (bypasses any store cache). None indicates an unreadable file."""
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


# ------------------------------------------------------------- router health

def _node_cache(base: str) -> Path:
    key = hashlib.sha256(base.encode()).hexdigest()
    return Path(_state_file()).parent / "nodes" / (key + ".json")


def _read_node(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("ids"), list):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _remember_node(path: Path, ids: list, model: str) -> str:
    with _STATE_LOCK:
        old = _read_node(path)
        preferred = model if model in ids else old.get("preferred", "")
        data = {"ids": ids, "preferred": preferred if preferred in ids else ""}
        if data != old:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(data), encoding="utf-8")
                tmp.replace(path)
            except OSError:
                pass  # A read-only profile can still use live results.
        return data["preferred"]


def _probe_router(base_url: str, model: str = "") -> dict:
    """One discovery contract for the active status chip and draft node picker."""
    base = base_url.strip().rstrip("/").removesuffix("/v1")
    if not re.fullmatch(r"https?://[^\s?#]+", base):
        return {"ok": False, "kind": "bad_request", "message": "Invalid node URL"}
    path = _node_cache(base)
    cfg = _llamacpp_cfg()
    result = {"ok": True, "base_url": base, "online": False, "cached": False,
              "model": model, "model_state": "", "models": [], "preferred": ""}
    try:
        with urllib.request.urlopen(f"{base}/v1/models", timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise ValueError("Expected a model list")
        rows = []
        for item in data["data"]:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id") or "").strip()
            if not mid:
                continue
            status = item.get("status")
            state = str(status.get("value") or "") if isinstance(status, dict) else ""
            arch = item.get("architecture") or {}
            outputs = arch.get("output_modalities") or item.get("output_modalities") or []
            rows.append({"id": mid, "status": state, "audio": "audio" in outputs if outputs else None,
                         "profile": _impl()._model_profile(mid, cfg)})
            if mid == model:
                result["model_state"] = state
        ids = [row["id"] for row in rows if row["audio"] is not False]
        result.update(online=True, models=rows, preferred=_remember_node(path, ids, model))
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError):
        old = _read_node(path)
        rows = [{"id": mid, "audio": None, "status": "", "profile": _impl()._model_profile(mid, cfg)}
                for mid in old.get("ids", []) if isinstance(mid, str)]
        result.update(cached=bool(rows), models=rows, preferred=old.get("preferred", ""))
    return result
