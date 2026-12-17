"""/models — router model list for the picker (audio-modality flag per model)."""

from __future__ import annotations

import json
import re
import urllib.request
from typing import Any, Optional


def setup(router, C) -> None:
    @router.get("/models")
    def get_models(base_url: Optional[str] = None) -> dict:
        """Router model list for the model picker. ``?base_url=`` overrides the
        configured node (the dialog's Test button probes a draft URL)."""
        base = str(base_url or C._effective_settings()["base_url"] or "").strip().rstrip("/")
        if not base or not re.fullmatch(r"https?://\S+", base):
            return {"ok": False, "kind": "bad_request", "message": f"invalid base_url: {base!r}"}
        base = base.removesuffix("/v1")
        cfg = C._llamacpp_cfg()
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
                outputs = arch.get("output_modalities") or item.get("output_modalities") or []
                # Some OpenAI-style endpoints return IDs with no modalities at all.
                out["models"].append({
                    "id": mid, "status": state,
                    "audio": "audio" in outputs if outputs else None,
                    "profile": C._impl()._model_profile(mid, cfg),
                })
        except Exception as exc:  # noqa: BLE001 - offline node is a normal state
            out["message"] = str(exc)[:200]
        return out
