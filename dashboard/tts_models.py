"""Fetch models for the requested node without changing the active configuration."""

from typing import Optional


def setup(router, C) -> None:
    @router.get("/models")
    def get_models(base_url: Optional[str] = None) -> dict:
        if base_url is None:
            settings = C._effective_settings()
            return C._probe_router(settings["base_url"], settings["model"])
        return C._probe_router(base_url)
