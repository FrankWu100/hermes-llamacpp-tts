"""Async preview jobs.

The desktop bridge cuts a single RPC at 30s; a cold synthesis (model waking
from sleep) runs longer. /preview therefore starts a background job and the
UI polls /preview_job — every individual call stays well under the limit.

Stream mode (``stream: true`` in the /preview payload): the provider POSTs
``response_format=pcm`` + ``stream_format=audio`` and appends the arriving
16-bit LE mono PCM to the job's buffer; the UI polls /preview_job?offset=N
for the incremental bytes and plays them through Web Audio, so audio starts
with the first generated seconds instead of the whole clip. Routers that
reject the streaming request fall back to plain WAV (job flips
``stream: false, fallback: true`` and delivers audio_b64 as usual).
"""

from __future__ import annotations

import base64
import logging
import os
import re
import shutil
import tempfile
import threading
from contextvars import copy_context
import time
import uuid

logger = logging.getLogger("llamacpp_tts.preview")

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
    def _wav_result(provider, impl, text, out_path, voice_id):
        provider.synthesize(text, out_path, format="wav", voice=voice_id)
        with open(out_path, "rb") as fh:
            audio = fh.read()
        _, pcm, byte_rate = impl._wav_pcm(audio)
        return audio, round(len(pcm) / byte_rate, 2)

    def _run_preview_job(jid: str, text: str, voice_id, stream: bool) -> None:
        impl = C._impl()
        provider = impl.LlamaCppTTSProvider()
        tmpdir = tempfile.mkdtemp(prefix="llamacpp-tts-preview-")
        out_path = os.path.join(tmpdir, "preview.wav")
        try:
            if stream:
                def _on_chunk(b: bytes) -> None:
                    with _JOBS_LOCK:
                        job = _JOBS.get(jid)
                        if job is not None and job.get("state") == "running" and job.get("stream"):
                            job["buf"].extend(b)
                try:
                    fmt = provider.stream_pcm(text, voice=voice_id, on_chunk=_on_chunk)
                    with _JOBS_LOCK:
                        job = _JOBS.get(jid)
                        if job is None:
                            return
                        nbytes = len(job["buf"])
                        job.update(
                            state="done",
                            format=fmt,
                            duration_s=round(nbytes / (fmt["sample_rate"] * 2 * fmt["channels"]), 2),
                        )
                    return
                except impl.StreamNotSupported as exc:
                    logger.info("llamacpp-tts preview: %s — falling back to wav", exc)
                    with _JOBS_LOCK:
                        job = _JOBS.get(jid)
                        if job is None:
                            return
                        job.update(stream=False, fallback=True, buf=bytearray())
            audio, dur = _wav_result(provider, impl, text, out_path, voice_id)
            with _JOBS_LOCK:
                job = _JOBS.get(jid)
                if job is not None and job.get("state") == "running":
                    job.update(
                        state="done",
                        audio_b64=base64.b64encode(audio).decode("ascii"),
                        duration_s=dur,
                    )
        except Exception as exc:  # noqa: BLE001 - job must never die silently
            with _JOBS_LOCK:
                job = _JOBS.get(jid)
                if job is not None and job.get("state") == "running":
                    job.update(state="error", message=str(exc)[:400])
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    @router.post("/preview")
    def post_preview(payload: dict) -> dict:
        payload = payload or {}
        text = str(payload.get("text") or "").strip() or "哈囉,這是本地 TTS 的語音測試。"
        text = text[:200]
        voice_id = payload.get("voice_id")
        voice_id = str(voice_id).strip() if voice_id is not None else None
        if voice_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", voice_id):
            if voice_id.lower() != "none":
                return {"ok": False, "kind": "bad_request", "message": f"invalid voice_id: {voice_id!r}"}
        stream = bool(payload.get("stream"))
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
                "stream": stream,
                "buf": bytearray() if stream else None,
            }
        threading.Thread(target=copy_context().run, args=(_run_preview_job, jid, text, voice_id, stream), daemon=True).start()
        return {"ok": True, "job": jid, "state": "running", "stream": stream}

    @router.get("/preview_job")
    def get_preview_job(id: str, offset: int = 0) -> dict:
        with _JOBS_LOCK:
            job = _JOBS.get(id)
            job = dict(job) if job else None
        if job is None:
            return {"ok": False, "kind": "not_found", "message": "unknown or expired job id"}
        state = job["state"]
        if job.get("stream") and state in ("running", "done"):
            off = max(0, int(offset or 0))
            off -= off % 2  # keep 16-bit samples aligned
            with _JOBS_LOCK:
                live = _JOBS.get(id)
                full = bytes(live["buf"]) if live is not None and live.get("buf") else b""
            delta = full[off:]
            delta = delta[: len(delta) - (len(delta) % 2)]
            resp = {
                "ok": True, "state": state, "stream": True,
                "format": job.get("format"),
                "next_offset": off + len(delta), "total": len(full),
                "elapsed_s": round(time.time() - job["created"], 1),
            }
            if delta:
                resp["pcm_b64"] = base64.b64encode(delta).decode("ascii")
            if state == "done":
                resp["duration_s"] = job.get("duration_s")
            return resp
        if state == "running":
            return {"ok": True, "state": "running", "elapsed_s": round(time.time() - job["created"], 1)}
        if state == "done":
            out = {
                "ok": True,
                "state": "done",
                "audio_b64": job["audio_b64"],
                "duration_s": job["duration_s"],
                "text": job["text"],
                "voice_id": job["voice_id"],
            }
            if job.get("fallback"):
                out["fallback"] = True
            return out
        return {"ok": False, "kind": "synth_failed", "message": job.get("message", "synthesis failed")}
