"""Synthesis settings routes: GET/POST /settings with post-write disk verification."""

from __future__ import annotations

import re


def setup(router, C) -> None:
    @router.get("/settings")
    def get_settings() -> dict:
        return {"ok": True, "settings": C._effective_settings()}

    @router.post("/settings")
    def post_settings(payload: dict) -> dict:
        payload = payload or {}
        errors = []
        for key, (lo, hi) in C._SETTING_RANGES.items():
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
            err = C._write_setting(key, value)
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
                    err = C._write_setting("timeout", value)
                    if err:
                        errors.append(err)
        for key in ("base_url", "model"):
            if key not in payload:
                continue
            value = str(payload[key] or "").strip()
            if not value or len(value) > C._SETTING_STR_MAX[key] or re.search(r"\s", value):
                errors.append(f"{key}: invalid value")
                continue
            if key == "base_url" and not re.fullmatch(r"https?://\S+", value):
                errors.append("base_url: must start with http:// or https://")
                continue
            err = C._write_setting(key, value)
            if err:
                errors.append(err)
        # Verify the writes actually landed on disk: a silent no-op (managed-mode
        # return, scope mismatch, lock refusal) must surface as an error instead of
        # a fake-success toast with values that snap back on the next refetch.
        # Unreadable config → skip verification rather than emit false errors.
        if not errors:
            on_disk = C._read_raw_llamacpp()
            if on_disk is not None:
                numeric = set(C._SETTING_RANGES) | {"timeout"}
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
                    "settings": C._effective_settings()}
        return {"ok": True, "settings": C._effective_settings()}
