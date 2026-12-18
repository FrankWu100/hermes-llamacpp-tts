"""Status: provider, router, settings and actual loaded dashboard runtime.

The additive runtime marker is separate from functional API compatibility.
Hermes owns remount; the plugin only reports mismatched loaded code.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Optional

API_VERSION = 10


def setup(router, C) -> None:
    # A dashboard API and its sibling can have different generations if the
    # host did not reload them together. Report unknown instead of disk version.
    runtime = getattr(C, "_runtime_info", None)
    seen_frontends = set()

    def loaded_runtime():
        return runtime("dashboard") if callable(runtime) else {
            "role": "dashboard", "revision": None, "pid": os.getpid(),
            "loaded_at": None, "config_writer": "unknown"}

    @router.get("/status")
    def get_status(frontend_revision: Optional[str] = None) -> dict:
        info = loaded_runtime()
        # The frontend marker is client-reported, diagnostic only. Log one
        # bounded entry per valid revision per mount, not per status poll.
        if (isinstance(frontend_revision, str)
                and re.fullmatch(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}", frontend_revision)
                and frontend_revision not in seen_frontends and len(seen_frontends) < 16):
            seen_frontends.add(frontend_revision)
            logging.getLogger("llamacpp_tts").info(
                "TTS frontend/backend: reported_frontend=%s dashboard_revision=%s pid=%s loaded_at=%s api=%s writer=%s",
                frontend_revision, info.get("revision"), info.get("pid"),
                info.get("loaded_at"), API_VERSION, info.get("config_writer"))
        tts = C._tts_cfg()
        provider = str(tts.get("provider") or "")
        settings = C._effective_settings()
        router_state = C._probe_router(settings["base_url"], settings["model"])
        snapshot = C._selection_snapshot()
        return {
            "ok": True,
            "api": API_VERSION,
            "runtime": info,
            "provider": provider,
            "provider_is_llamacpp": provider == C.PLUGIN_NAME,
            "router": router_state,
            "selected": snapshot["selected"] if settings["profile"] == "fish" else {"mode": "none"},
            "selection_file": snapshot["selection_file"],
            "settings": settings,
        }
