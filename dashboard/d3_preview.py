"""Async preview jobs.

The desktop bridge cuts a single RPC at 30s; a cold synthesis (model waking
from sleep) runs longer. /preview therefore starts a background job and the
UI polls /preview_job — every individual call stays well under the limit.
"""

from __future__ import annotations

import base64
import os
import re
import shutil
import tempfile
import threading
import time
import uuid

_JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.Lock()
_JOB_TTL_SECONDS = 600
_MAX_RUNNING_JOBS = 4


def _prune_jobs() -> None:
    now = time.time()
    with _JOBS_LOCK:
        for jid in [k for k, v in _JOBS.items() if now - v["created"] > _JOB_TTL_SECONDS]:
            _JOBS.pop(jid, None)


def setup(router, C) -> None:
    def _run_preview_job(jid: str, text: str, voice_id) -> None:
        impl = C._impl()
        provider = impl.Drama3LocalTTSProvider()
        tmpdir = tempfile.mkdtemp(prefix="d3-preview-")
        out_path = os.path.join(tmpdir, "preview.wav")
        try:
            provider.synthesize(text, out_path, format="wav", voice=voice_id)
            with open(out_path, "rb") as fh:
                audio = fh.read()
            _, pcm, byte_rate = impl._wav_pcm(audio)
            with _JOBS_LOCK:
                _JOBS[jid].update(
                    state="done",
                    audio_b64=base64.b64encode(audio).decode("ascii"),
                    duration_s=round(len(pcm) / byte_rate, 2),
                )
        except Exception as exc:  # noqa: BLE001 - job must never die silently
            with _JOBS_LOCK:
                _JOBS[jid].update(state="error", message=str(exc)[:400])
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    @router.post("/preview")
    def post_preview(payload: dict) -> dict:
        payload = payload or {}
        text = str(payload.get("text") or "").strip() or "哈囉,這是本地 Drama-3 的語音測試。"
        text = text[:200]
        voice_id = payload.get("voice_id")
        voice_id = str(voice_id).strip() if voice_id is not None else None
        if voice_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", voice_id):
            if voice_id.lower() != "none":
                return {"ok": False, "kind": "bad_request", "message": f"invalid voice_id: {voice_id!r}"}
        _prune_jobs()
        with _JOBS_LOCK:
            running = sum(1 for v in _JOBS.values() if v["state"] == "running")
            if running >= _MAX_RUNNING_JOBS:
                return {"ok": False, "kind": "busy", "message": f"{running} previews already running"}
            jid = uuid.uuid4().hex[:12]
            _JOBS[jid] = {
                "state": "running",
                "created": time.time(),
                "text": text,
                "voice_id": voice_id or "current",
            }
        threading.Thread(target=_run_preview_job, args=(jid, text, voice_id), daemon=True).start()
        return {"ok": True, "job": jid, "state": "running"}

    @router.get("/preview_job")
    def get_preview_job(id: str) -> dict:
        with _JOBS_LOCK:
            job = _JOBS.get(id)
            job = dict(job) if job else None
        if job is None:
            return {"ok": False, "kind": "not_found", "message": "unknown or expired job id"}
        if job["state"] == "running":
            return {"ok": True, "state": "running", "elapsed_s": round(time.time() - job["created"], 1)}
        if job["state"] == "done":
            return {
                "ok": True,
                "state": "done",
                "audio_b64": job["audio_b64"],
                "duration_s": job["duration_s"],
                "text": job["text"],
                "voice_id": job["voice_id"],
            }
        return {"ok": False, "kind": "synth_failed", "message": job.get("message", "synthesis failed")}