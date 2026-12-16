"""Drama-3 local voice UI backend — mounted at ``/api/plugins/drama3-local/``.

Thin entry point. The implementation is modularised into sibling modules —
``d3_common`` (shared helpers) plus one module per feature area — loaded
through importlib under the remount-tracked name
``hermes_dashboard_plugin_drama3-local_<module>`` so a plugin toggle always
re-imports fresh code (hermes_cli.web_server_plugin_remount pops every module
with that prefix whose file lives in this directory):

|- d3_common.py    agent-side impl loading, config, voice roots/scan, state file,
│                  settings helpers, router health probe
|- d3_status.py    GET  /status
|- d3_voices.py    GET  /voices, POST /selected, POST /clone
|- d3_cloud.py     GET  /cloud_model, POST /cloud_import  (Fish Audio fetch)
|- d3_settings.py  GET/POST /settings  (post-write disk verification)
|- d3_models.py    GET  /models  ?base_url=<override>
|- d3_preview.py   POST /preview + GET /preview_job  (async synth jobs)

Serves the desktop plugin (``desktop/plugin.js``): voice catalog from the
plugin's own storage (``<HERMES_HOME>/voices/drama3-local`` by default),
dvoice-compatible selection switching, synthesis settings, router health, and
short preview synthesis through the drama3-local agent-side plugin. Pure
Python — no dependency on the older PowerShell scripts; the folder/state
conventions stay compatible with them.

Route contract: every response is HTTP 200 JSON with ``ok: true`` on success or
``{ok: false, kind, message}`` for domain errors, so the UI never has to parse
HTTP error bodies.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from typing import Optional

from fastapi import APIRouter, Depends

PLUGIN_NAME = "drama3-local"
_DASH_DIR = os.path.dirname(os.path.abspath(__file__))

# Feature modules, loaded in order; each exposes setup(router, common).
_MODULES = (
    "d3_status.py",
    "d3_voices.py",
    "d3_cloud.py",
    "d3_settings.py",
    "d3_models.py",
    "d3_preview.py",
)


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


def _load_sibling(fname: str):
    """Import a dashboard sibling by path under the remount-tracked module name.

    A bare ``import d3_common`` would be untracked: the remount pops only
    modules named ``hermes_dashboard_plugin_<plugin>_*`` whose file lives in
    the dashboard directory, so untracked copies would keep serving stale
    code after an update."""
    mod_name = f"hermes_dashboard_plugin_{PLUGIN_NAME}_{fname[:-3]}"
    existing = sys.modules.get(mod_name)
    if existing is not None:
        return existing
    path = os.path.join(_DASH_DIR, fname)
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"drama3-local: cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


common = _load_sibling("d3_common.py")
for _fname in _MODULES:
    _load_sibling(_fname).setup(router, common)