"""/status — provider + router health + current selection + settings."""

from __future__ import annotations


def setup(router, C) -> None:
    @router.get("/status")
    def get_status() -> dict:
        tts = C._tts_cfg()
        provider = str(tts.get("provider") or "")
        settings = C._effective_settings()
        return {
            "ok": True,
            "provider": provider,
            "provider_is_drama3": provider == C.PLUGIN_NAME,
            "router": C._probe_router(settings["base_url"], settings["model"]),
            "selected": C._current_selection(),
            "settings": settings,
        }