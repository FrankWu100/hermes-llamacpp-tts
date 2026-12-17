"""/status — provider + router health + current selection + settings.

``api`` carries the backend API version: the desktop frontend hot-reloads on
save while the gateway only re-imports the backend on a plugin toggle, so the
dialog compares versions and warns instead of 404-ing on newer features.
Bump API_VERSION whenever routes change.
"""

from __future__ import annotations

API_VERSION = 5


def setup(router, C) -> None:
    @router.get("/status")
    def get_status() -> dict:
        tts = C._tts_cfg()
        provider = str(tts.get("provider") or "")
        settings = C._effective_settings()
        return {
            "ok": True,
            "api": API_VERSION,
            "provider": provider,
            "provider_is_llamacpp": provider == C.PLUGIN_NAME,
            "router": C._probe_router(settings["base_url"], settings["model"]),
            "selected": C._current_selection() if settings["profile"] == "fish" else {"mode": "none"},
            "settings": settings,
        }
