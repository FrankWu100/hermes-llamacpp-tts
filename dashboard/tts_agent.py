"""Hermes agent tools. No Desktop server, FastAPI or shell required."""

import ipaddress
import json
import logging
import os
import threading
from urllib.parse import urlsplit

from . import tts_common as C

AGENT_REVISION = "0.3.17"
_LOCK = threading.Lock()


def _agent_runtime():
    runtime = getattr(C, "_runtime_info", None)
    info = runtime("agent") if callable(runtime) else {
        "role": "agent", "revision": None, "pid": os.getpid(),
        "loaded_at": None, "config_writer": "unknown"}
    return {**info, "tools_revision": AGENT_REVISION}

_URL = {"type": "string", "description": "Trusted speech server URL, optionally ending in /v1."}
_GET = {
    "action": {"type": "string", "enum": ["status", "models", "voices"]},
    "base_url": _URL,
}
_SET = {
    "base_url": _URL,
    "model": {"type": "string", "description": "Exact ID or unique part of a listed model ID."},
    "voice_id": {"type": "string", "description": "Local ID, unique title or 'none' to clear."},
    "edit_voice": {
        "type": "object", "description": "Edit local voice display metadata without selecting it; use alone.",
        "properties": {
            "voice_id": {"type": "string", "description": "Exact local reference voice ID from the list."},
            **{k: {"type": "string", "maxLength": n, "description": "Empty string restores the original."}
               for k, n in C._VOICE_EDIT_LIMITS.items()},
        },
        "required": ["voice_id"], "additionalProperties": False,
    },
    "confirm_remote": {"type": "string", "description": "Exact destination URL only after user confirmation."},
    **{k: {"type": "integer", "minimum": lo, "maximum": hi}
       for k, (lo, hi) in C._SETTING_RANGES.items()},
    "timeout": {"type": "number", "minimum": 10, "maximum": 3600},
}


def _fail(kind, message, **details):
    return {"ok": False, "kind": kind, "message": message, **details}


def _endpoint(value):
    if not isinstance(value, str) or len(value) > 300 or any(c.isspace() or c in "\\?#@" for c in value):
        raise ValueError
    url = urlsplit(value)
    if url.scheme not in ("http", "https") or not url.hostname or url.port == 0:
        raise ValueError
    return value.rstrip("/").removesuffix("/v1")


def _loopback(base):
    host = urlsplit(base).hostname
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _voices(saved=None):
    saved = C._current_selection() if saved is None else saved
    settings = C._effective_settings()
    enabled = settings["profile"] == "fish" and not C._llamacpp_cfg().get("speaker_ref_audio")
    rows = [{"id": "none", "title": "Default (no reference)",
             "description": "Use the model's default speech without a reference audio clip.",
             "tags": [], "languages": [], "requires_reference": False,
             "has_transcript": False, "current": bool(enabled and saved["mode"] == "none"),
             "selectable": bool(enabled)}]
    rows.extend({**{k: row[k] for k in ("id", "title", "description", "tags", "languages")},
                 "requires_reference": True, "has_transcript": bool(row["transcript"]),
                 "current": bool(enabled and saved.get("id") == row["id"]),
                 "selectable": bool(enabled and row["transcript"])}
                for row in C._scan_voices())
    return [{"number": i, **row} for i, row in enumerate(rows)]


def _match(query, rows):
    q = query.casefold()
    exact = [r for r in rows if r["id"] == query]
    if exact:
        return exact
    names = [r for r in rows if q in (r["id"].casefold(), r.get("title", "").casefold())]
    return names or [r for r in rows if q in r["id"].casefold() or q in r.get("title", "").casefold()]


def _choices(kind, matches, rows):
    return _fail("ambiguous" if matches else "not_found", f"Choose one exact {kind} ID.",
                 candidates=[{k: r[k] for k in ("number", "id", "title") if k in r} for r in matches or rows])


def _models(node):
    return [m for m in node.get("models", []) if m["audio"] is not False]


def _status(settings, node):
    cfg = C._llamacpp_cfg()
    snapshot = C._selection_snapshot()
    saved = snapshot["selected"]
    active = saved
    if settings["profile"] == "basic":
        active = {"mode": "basic", "preset": (cfg.get("preset_voices") or {}).get(settings["model"])}
    elif cfg.get("speaker_ref_audio"):
        active = {"mode": "config_override"}
    return {"ok": True, "provider": C._tts_cfg().get("provider"), "settings": settings,
            "runtime": _agent_runtime(),
            "online": node["online"], "cached": node["cached"],
            "model_listed": any(m["id"] == settings["model"] for m in _models(node)),
            "selected": active, "saved_reference": saved,
            "selection_file": snapshot["selection_file"]}


def _get(args):
    action = args.get("action")
    if action not in ("status", "voices", "models") or ("base_url" in args and action != "models"):
        return _fail("validation", "Use status, voices or models. Only models accepts base_url.")
    if action == "voices":
        snapshot = C._selection_snapshot()
        return {"ok": True, "voices": _voices(snapshot["selected"]),
                "saved_reference": snapshot["selected"], "selection_file": snapshot["selection_file"]}
    settings = C._effective_settings()
    base = _endpoint(args.get("base_url", settings["base_url"]))
    node = C._probe_router(base)
    if action == "models":
        return {"ok": True, "base_url": base, "online": node["online"],
                "cached": node["cached"], "models": _models(node)}
    return _status(settings, node)


def _set(args):
    if "edit_voice" in args:
        edit = args["edit_voice"]
        if (len(args) != 1 or not isinstance(edit, dict) or "voice_id" not in edit
                or edit.keys() - (C._VOICE_EDIT_LIMITS.keys() | {"voice_id"})):
            return _fail("validation", "Use edit_voice alone with a local voice ID and custom fields.")
        return C._edit_voice({"id": edit["voice_id"], **{k: v for k, v in edit.items() if k != "voice_id"}})
    if not (args.keys() - {"confirm_remote"}):
        return _fail("validation", "Provide at least one setting.")
    old = C._effective_settings()
    base = _endpoint(args.get("base_url", old["base_url"]))
    changed = base != _endpoint(old["base_url"])
    cfg = C._llamacpp_cfg()
    patch = {k: v for k, v in args.items() if k not in ("voice_id", "confirm_remote")}
    for key in ("voice_id", "model"):
        if key in args and (not isinstance(args[key], str) or not args[key].strip()):
            return _fail("validation", f"Invalid {key}")
    node = C._probe_router(base)
    if not node.get("online"):
        return _fail("offline", "Cannot refresh this node. No settings changed.", cached=node.get("cached", False))
    rows = _models(node)
    target = args.get("model", old["model"]).strip()
    matches = _match(target, rows) if "model" in args else [m for m in rows if m["id"] == target]
    if len(matches) != 1:
        return _choices("model", matches, rows)
    model = matches[0]
    if "model" in patch:
        patch["model"] = model["id"]
    fish = model["profile"] == "fish"
    if not fish and args.keys() & {"voice_id", "seed", "n_predict"}:
        return _fail("unsupported", "Basic models do not accept Fish reference voices, seed or n_predict.")
    vid = args.get("voice_id")
    if vid is not None:
        if cfg.get("speaker_ref_audio"):
            return _fail("override", "A configured speaker_ref_audio overrides the local voice selection.")
        vid = vid.strip()
        if vid.casefold() != "none":
            voices = _voices()
            candidates = _match(vid, voices)
            if len(candidates) != 1:
                return _choices("voice", candidates, voices)
            vid = candidates[0]["id"]
        else:
            vid = "none"
        check = C._select_voice(vid, check_only=True)
        if not check["ok"]:
            return check

    # Discovery is anonymous. A later synthesis may send credentials or an existing clip.
    remote = not _loopback(base)
    activates_reference = fish and (vid not in (None, "none") or
        (vid is None and old["profile"] != "fish" and
         (cfg.get("speaker_ref_audio") or C._current_selection().get("id"))))
    if ((changed and (remote or cfg.get("api_key"))) or (remote and activates_reference)):
        if args.get("confirm_remote") != base:
            return _fail("confirmation_required",
                         "Confirm this destination before sending text, reference audio, transcript "
                         "or configured credentials. No settings changed.", destination=base)

    if patch:
        result = C._save_settings(patch)
        if not result["ok"]:
            return result
    if vid is not None:
        result = C._select_voice(vid)
        if not result["ok"]:
            return _fail("write", "Voice could not be selected. Recheck settings.", settings_saved=bool(patch))
    current = C._effective_settings()
    if any(current.get(k) != v for k, v in patch.items()) or (
            vid is not None and C._current_selection().get("id") != (None if vid == "none" else vid)):
        return _fail("write", "Active settings differ from the request. Check status.")
    return _status(current, node)


def _handler(fn, fields):
    def run(args, **kwargs):
        try:
            if not isinstance(args, dict) or args.keys() - fields.keys():
                result = _fail("validation", "Unsupported tool arguments.")
            elif fn is _set:
                with _LOCK:
                    result = fn(args)
            else:
                result = fn(args)
        except ValueError:
            result = _fail("validation", "Invalid value. Use an HTTP(S) node URL without credentials or query.")
        except (Exception, SystemExit):
            result = _fail("error", "Operation failed. Check active settings before retrying.")
        return json.dumps(result, ensure_ascii=False)
    return run


def register_tools(ctx):
    for name, fn, fields, description in (
        ("llamacpp_tts_get", _get, _GET, "Read TTS status, list models on a node, or list numbered local voices."),
        ("llamacpp_tts_set", _set, _SET, "Apply TTS settings or edit local voice display metadata in this Hermes profile."),
    ):
        params = {"type": "object", "properties": fields, "additionalProperties": False}
        if fn is _get:
            params["required"] = ["action"]
        registration = ctx.register_tool(name=name, toolset="llamacpp_tts", description=description,
                          schema={"name": name, "description": description, "parameters": params},
                          handler=_handler(fn, fields))
        if registration is None:
            logging.getLogger("llamacpp_tts").debug("No registration handle for %s; check Hermes tool discovery", name)
    info = _agent_runtime()
    logging.getLogger("llamacpp_tts").info(
        "TTS agent tools registered: tools_revision=%s config_revision=%s pid=%s loaded_at=%s",
        info["tools_revision"], info["revision"], info["pid"], info["loaded_at"])
