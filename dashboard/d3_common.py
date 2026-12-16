"""Shared helpers for the drama3-local dashboard backend.

Loaded by ``plugin_api.py`` through importlib under the tracked name
``hermes_dashboard_plugin_drama3-local_d3_common`` — the gateway remount
(``hermes_cli.web_server_plugin_remount``) pops every module with that prefix
whose file lives in the dashboard directory, so toggling the plugin always
re-imports fresh code. Never import these siblings by bare name (sys.path):
untracked copies would keep serving stale code after a remount.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import threading
import urllib.request
from pathlib import Path
from typing import Any, Optional

PLUGIN_NAME = "drama3-local"

ROOT = Path(__file__).resolve().parents[1]

# ------------------------------------------------------------- agent-side impl reuse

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


# ------------------------------------------------------------- catalog / selection

def _voice_roots() -> list[str]:
    """Configured ``voice_roots`` or the plugin-owned default
    (``<HERMES_HOME>/voices/drama3-local`` — defined in ``__init__.py``)."""
    impl = _impl()
    roots = _drama3_cfg().get("voice_roots") or impl.DEFAULT_VOICE_ROOTS
    return [_expand(r) for r in roots if str(r).strip()]


def _clone_root() -> str:
    """Where cloned / cloud-fetched voices land: ``tts.drama3-local.clone_root``
    if set, else the first voice root (plugin-owned storage by default)."""
    cfg_root = str(_drama3_cfg().get("clone_root") or "").strip()
    if cfg_root:
        return _expand(cfg_root)
    roots = _voice_roots()
    if roots:
        return roots[0]
    return _expand(str(_impl().DEFAULT_VOICE_ROOTS[0]))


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


# ------------------------------------------------------------- settings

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


# ------------------------------------------------------------- router health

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