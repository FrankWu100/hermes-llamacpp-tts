"""Hermes TTS provider for llama.cpp-compatible speech endpoints."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from pathlib import Path
import shutil
import subprocess
import urllib.error
import urllib.request
from typing import Any, Optional

try:  # plugin runtime always has Hermes importable; keep standalone probes working
    from agent.tts_provider import TTSProvider
except ImportError:  # pragma: no cover
    TTSProvider = object  # type: ignore[assignment,misc]

logger = logging.getLogger("llamacpp_tts")
PROVIDER_REVISION = "0.3.12"


class StreamNotSupported(RuntimeError):
    """The router rejected the pcm + stream_format request (older router build)."""

DEFAULT_BASE_URL = "http://127.0.0.1:9932"
DEFAULT_MODEL = "ggml-org/drama-3-GGUF:Q4_K_M"


def _home():
    try:
        from hermes_constants import get_hermes_home
    except ImportError:
        home = os.environ.get("HERMES_HOME")
        if not home and os.name == "nt" and os.environ.get("LOCALAPPDATA"):
            home = os.path.join(os.environ["LOCALAPPDATA"], "hermes")
        return home or os.path.expanduser("~/.hermes")
    return get_hermes_home()


def _state_file():
    return os.path.join(_home(), "plugin-data", "llamacpp-tts", "selected-voice.json")


def _library_file():
    return Path(_state_file()).with_name("voice-library.json")


def _library_state(*, strict=False) -> dict:
    """Profile-local UI/library preferences; keep selection state backward compatible."""
    try:
        data = json.loads(_library_file().read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("Invalid voice library")
        for key in ("favorites", "removed"):
            items = data.get(key, [])
            if not isinstance(items, list) or any(
                not isinstance(item, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", item)
                for item in items
            ):
                raise ValueError("Invalid voice library")
        return {"favorites": list(dict.fromkeys(data.get("favorites", []))),
                "removed": list(dict.fromkeys(data.get("removed", [])))}
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        if strict:
            raise
        logger.warning("Could not read voice library preferences")
    return {"favorites": [], "removed": []}


def _voice_roots(cfg):
    roots = cfg.get("voice_roots") or []
    if isinstance(roots, str):
        roots = [roots]
    paths = [_expand(p) for p in roots if str(p).strip()]
    if not paths:
        paths.append(os.path.join(_home(), "voices", "llamacpp-tts"))
    if cfg.get("clone_root"):
        paths.insert(0, _expand(cfg["clone_root"]))
    return list(dict.fromkeys(paths))


def _model_profile(model, cfg):
    """Output modality alone does not establish support for speaker references."""
    overrides = cfg.get("model_profiles")
    override = overrides.get(model) if isinstance(overrides, dict) else None
    if override in ("basic", "fish"):
        return override
    if re.search(r"(?<![a-z0-9])(?:drama[-_]?3|s2[-_]?pro)(?![a-z0-9])", model, re.I):
        return "fish"
    return "basic"


def _catalog(cfg, voice_id=None, *, include_removed=False) -> list[dict]:
    library = _library_state()
    removed = set(library["removed"]) if not include_removed else set()
    favorites = set(library["favorites"])
    voices: dict[str, dict] = {}
    for root in _voice_roots(cfg):
        if not os.path.isdir(root):
            continue
        try:
            entries = [voice_id] if voice_id else sorted(os.listdir(root))
        except OSError:
            continue
        for entry in entries:
            if entry in voices or entry in removed or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", entry) or entry.lower() == "none":
                continue
            d = os.path.join(root, entry)
            ref = next((os.path.join(d, n) for n in ("reference.mp3", "reference.wav")
                        if os.path.isfile(os.path.join(d, n))), None)
            if not ref:
                continue
            title, description, tags, languages = entry, "", [], []
            meta = os.path.join(d, "voice.json")
            if not os.path.isfile(meta):
                continue
            try:
                with open(meta, "rb") as fh:
                    j = json.loads(fh.read().decode("utf-8-sig"))
                title = str(j.get("title") or entry)
                description = str(j.get("description") or "")[:200]
                custom_name = j.get("custom_name")
                custom_note = j.get("custom_note")
                custom_name = custom_name.strip() if isinstance(custom_name, str) else ""
                custom_note = custom_note.strip() if isinstance(custom_note, str) else ""
                tags = [str(t) for t in (j.get("tags") or [])][:10]
                languages = [str(x) for x in (j.get("languages") or [])][:6]
            except (OSError, ValueError, TypeError, AttributeError):
                continue
            transcript = os.path.join(d, "reference.txt")
            has_transcript = os.path.isfile(transcript)
            voices[entry] = {
                "id": entry, "favorite": entry in favorites, "title": custom_name or title, "description": custom_note or description,
                "original_title": title, "original_description": description,
                "custom_name": custom_name, "custom_note": custom_note,
                "tags": tags, "languages": languages,
                "audio": ref,
                "transcript": transcript if has_transcript else None,
            }
    return sorted(voices.values(), key=lambda v: (v["title"] or v["id"]).lower())


N_PREDICT_RANGE = (512, 3072)
SEED_RANGE = (0, 4294967295)
CHUNK_CHARS_RANGE = (40, 500)
# Drama-3 frame budget: n_predict tokens x 2048
# samples/token at 44100 Hz — a chunk whose audio reaches this was truncated.
SAMPLES_PER_TOKEN = 2048
SAMPLE_RATE = 44100
_FRAME_SLACK = 0.15

# Sentence-boundary punctuation for chunk splitting.
_BOUNDARY = re.compile(r"[。！？!?；;\n]|\.(?=\s|$)")


def _expand(path: str) -> str:
    return os.path.expanduser(os.path.expandvars(str(path)))


def _section() -> dict:
    """The ``tts.llamacpp-tts`` config namespace ({} when absent or unreadable)."""
    try:
        from hermes_cli.config import load_config
        cfg = load_config()
    except Exception:
        return {}
    tts = cfg.get("tts") if isinstance(cfg, dict) else None
    sec = tts.get("llamacpp-tts") if isinstance(tts, dict) else None
    return sec if isinstance(sec, dict) else {}


def _validated_int(cfg: dict, key: str, default: int, bounds: tuple[int, int]) -> int:
    raw = cfg.get(key)
    value = int(raw) if raw is not None else default
    lo, hi = bounds
    if not lo <= value <= hi:
        raise ValueError(f"llamacpp-tts: {key}={value} out of range ({lo}..{hi}) — fix tts.llamacpp-tts.{key}")
    return value


# ---------------------------------------------------------------- WAV handling

def _wav_chunks(data: bytes):
    """Yield ``(name, payload)`` for each RIFF chunk; raise when not a WAV."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise RuntimeError("llamacpp-tts: server response is not a WAV file")
    pos = 12
    while pos + 8 <= len(data):
        name = data[pos:pos + 4]
        size = int.from_bytes(data[pos + 4:pos + 8], "little")
        start = pos + 8
        yield name, data[start:start + size]
        pos = start + size + (size % 2)


def _wav_pcm(data: bytes):
    """Return ``(fmt_payload, pcm_payload, byte_rate)`` from WAV bytes."""
    fmt = pcm = None
    byte_rate = 0
    for name, payload in _wav_chunks(data):
        if name == b"fmt " and len(payload) >= 16:
            fmt = payload
            byte_rate = int.from_bytes(payload[8:12], "little")
        elif name == b"data":
            pcm = payload
    if fmt is None or pcm is None or byte_rate <= 0:
        raise RuntimeError("llamacpp-tts: WAV missing fmt/data chunk or has zero byte rate")
    return fmt, pcm, byte_rate


def _concat_wav(parts: list[bytes]) -> bytes:
    """Concatenate same-format WAV PCM payloads (all chunks come from one server)."""
    fmts, pcms = [], []
    for part in parts:
        fmt, pcm, _ = _wav_pcm(part)
        fmts.append(fmt)
        pcms.append(pcm)
    if any(f != fmts[0] for f in fmts[1:]):
        raise RuntimeError("llamacpp-tts: chunk WAV formats differ; cannot merge without ffmpeg")
    pcm = b"".join(pcms)
    fmt = fmts[0]
    body = b"WAVE" + b"fmt " + len(fmt).to_bytes(4, "little") + fmt \
        + b"data" + len(pcm).to_bytes(4, "little") + pcm
    return b"RIFF" + (len(body) + 4).to_bytes(4, "little") + body


# ---------------------------------------------------------------- text chunking

def _split_text(text: str, limit: int) -> list[str]:
    """Sentence-aware split at <= *limit* chars."""
    chunks: list[str] = []
    rest = text.strip()
    while len(rest) > limit:
        cut = limit
        window = rest[:cut]
        breaks = list(_BOUNDARY.finditer(window))
        if breaks:
            last = breaks[-1]
            if last.end() >= cut // 2:
                cut = last.end()
        else:
            spaces = list(re.finditer(r"\s", window))
            if spaces and spaces[-1].end() >= cut // 2:
                cut = spaces[-1].end()
        chunks.append(rest[:cut].strip())
        rest = rest[cut:]
    if rest.strip():
        chunks.append(rest.strip())
    return [c for c in chunks if c]


# ---------------------------------------------------------------- voice resolution

def _read_transcript(path: str) -> str:
    with open(_expand(path), "rb") as fh:
        return fh.read().decode("utf-8-sig").strip()


def _resolve_reference(cfg: dict, voice_kwarg: Optional[str]) -> tuple[Optional[bytes], Optional[str], str]:
    """Return ``(audio_bytes, transcript, source_label)``; ``(None, None, ...)`` = default voice."""
    voice = (voice_kwarg or "").strip()
    if voice.lower() == "none":
        return None, None, "voice=none"
    if voice:
        return _load_voice(cfg, voice)

    # 2. explicit config override
    ref_audio = cfg.get("speaker_ref_audio")
    if ref_audio:
        ref_audio = _expand(ref_audio)
        if not os.path.isfile(ref_audio):
            raise RuntimeError(f"llamacpp-tts: speaker_ref_audio not found: {ref_audio}")
        text = cfg.get("speaker_ref_text")
        if not text:
            text_file = cfg.get("speaker_ref_text_file")
            if text_file:
                text = _read_transcript(text_file)
        if not text or not str(text).strip():
            raise RuntimeError("llamacpp-tts: speaker_ref_audio needs speaker_ref_text or speaker_ref_text_file")
        with open(ref_audio, "rb") as fh:
            return fh.read(), str(text).strip(), "config:speaker_ref_audio"

    try:
        with open(_state_file(), encoding="utf-8") as fh:
            selected = json.load(fh)["voice_id"]
    except FileNotFoundError:
        return None, None, "default"
    if not selected or selected in _library_state()["removed"]:
        return None, None, "default"
    return _load_voice(cfg, selected)


def _load_voice(cfg, voice):
    entry = next((v for v in _catalog(cfg) if v["id"] == voice), None)
    if not entry or not entry["transcript"]:
        raise RuntimeError(f"llamacpp-tts: missing or incomplete voice '{voice}'")
    transcript = _read_transcript(entry["transcript"])
    if not transcript:
        raise RuntimeError("llamacpp-tts: empty reference transcript")
    with open(entry["audio"], "rb") as fh:
        return fh.read(), transcript, f"voice:{voice}"


def _speech_body(cfg, model, voice, stream=False):
    body = {"model": model, "response_format": "wav"}
    if _model_profile(model, cfg) == "basic":
        if stream:
            raise StreamNotSupported("Basic models use WAV")
        presets = cfg.get("preset_voices")
        if isinstance(presets, dict) and presets.get(model):
            body["voice"] = str(presets[model])
        return body, float("inf")

    if stream:
        body.update(response_format="pcm", stream_format="audio")
    frames = _validated_int(cfg, "n_predict", 2048, N_PREDICT_RANGE)
    body.update(n_predict=frames, seed=_validated_int(cfg, "seed", 42, SEED_RANGE))
    audio, text, _ = _resolve_reference(cfg, voice)
    if audio is not None:
        body.update(speaker_ref_b64=base64.b64encode(audio).decode("ascii"), speaker_ref_text=text)
    extra = cfg.get("extra_body")
    if isinstance(extra, dict):
        for key, value in extra.items():
            if key not in ("voice", "stream_format", "input") and not key.startswith("speaker_ref"):
                body.setdefault(key, value)
    return body, frames * SAMPLES_PER_TOKEN / SAMPLE_RATE - _FRAME_SLACK


class LlamaCppTTSProvider(TTSProvider):
    """WAV synthesis and optional Fish reference-conditioned speech."""

    streams_pcm = False

    @property
    def name(self) -> str:
        return "llamacpp-tts"

    @property
    def display_name(self) -> str:
        return "llama.cpp TTS"

    def is_available(self) -> bool:
        # Never make network calls here (picker paints with it); the router is
        # local config, so availability = we have something to call.
        return True

    def get_setup_schema(self) -> dict:
        return {
            "name": self.display_name,
            "badge": "local",
            "tag": "tts",
            "env_vars": [],
        }

    def list_voices(self) -> list:
        cfg = _section()
        if _model_profile(str(cfg.get("model") or DEFAULT_MODEL), cfg) == "basic":
            return []
        return [{"id": v["id"], "display": v["title"]} for v in _catalog(cfg) if v["transcript"]]

    @property
    def voice_compatible(self) -> bool:
        return True

    # -- synthesis ---------------------------------------------------------

    def _post(self, url: str, body: dict, api_key: str, timeout: float) -> bytes:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:400]
            except Exception:
                pass
            raise RuntimeError(f"llamacpp-tts: HTTP {exc.code} from {url}: {detail}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError(
                f"llamacpp-tts: cannot reach {url} ({exc.reason}) — is the LMM router running?") from None

    def _post_stream(self, url: str, body: dict, api_key: str, timeout: float, on_bytes):
        """POST and consume an INCREMENTAL response (chunked pcm stream).
        Returns (sample_rate, bits, total_bytes). HTTPError passes through raw
        (caller decides on fallback); URLError is wrapped like _post."""
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            ctype = response.headers.get("Content-Type", "")
            rate, bits = SAMPLE_RATE, 16
            for part in ctype.split(";")[1:]:
                if "=" not in part:
                    continue
                key, val = part.strip().split("=", 1)
                try:
                    if key.lower() == "rate":
                        rate = int(val)
                    elif key.lower() == "bits":
                        bits = int(val)
                except ValueError:
                    pass
            total = 0
            while True:
                # 4KB reads: bigger buffers block until filled and delay the
                # first audible chunk (measured 6.8s vs 1.8s first audio).
                chunk = response.read(4096)
                if not chunk:
                    break
                total += len(chunk)
                if on_bytes is not None:
                    on_bytes(chunk)
            return rate, bits, total

    def stream_pcm(self, text: str, *, voice: Optional[str] = None,
                   model: Optional[str] = None, on_chunk=None) -> dict:
        """Stream synthesis via ``response_format=pcm`` + ``stream_format=audio``:
        on_chunk(raw 16-bit LE PCM bytes) fires as audio arrives, so callers can
        start playback before generation finishes. The router emits MONO (its
        WAV output verifies 1ch/44100/16-bit). Raises StreamNotSupported when
        the router rejects the streaming request on the first chunk — callers
        may then fall back to plain wav synthesis."""
        if not text or not text.strip():
            raise ValueError("llamacpp-tts: empty text")
        cfg = _section()
        base_url = str(cfg.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        url = base_url + ("" if base_url.endswith("/v1") else "/v1") + "/audio/speech"
        model = str(model or cfg.get("model") or DEFAULT_MODEL)
        api_key = str(cfg.get("api_key") or "").strip()
        chunk_chars = _validated_int(cfg, "chunk_chars", 200, CHUNK_CHARS_RANGE)
        timeout = float(cfg.get("timeout") or 300)
        body, frame_limit_s = _speech_body(cfg, model, voice, stream=True)
        chunks = _split_text(text, chunk_chars)
        total_bytes = 0
        rate = SAMPLE_RATE
        bits = 16
        for idx, chunk_text in enumerate(chunks):
            body["input"] = chunk_text
            try:
                rate, bits, nbytes = self._post_stream(url, body, api_key, timeout, on_chunk)
            except urllib.error.HTTPError as exc:
                if idx == 0 and exc.code in (400, 404, 405, 406, 415, 422, 500, 501):
                    raise StreamNotSupported(
                        f"llamacpp-tts: router rejected pcm/stream_format (HTTP {exc.code})") from None
                raise RuntimeError(
                    f"llamacpp-tts: HTTP {exc.code} from {url} during stream") from None
            except urllib.error.URLError as exc:
                raise RuntimeError(
                    f"llamacpp-tts: cannot reach {url} ({exc.reason}) — is the LMM router running?") from None
            seconds = nbytes / (rate * 2)  # mono 16-bit
            if seconds >= frame_limit_s:
                raise RuntimeError(
                    f"llamacpp-tts: chunk reached the n_predict frame limit ({seconds:.1f}s >= {frame_limit_s:.1f}s) — "
                    f"lower tts.llamacpp-tts.chunk_chars or raise n_predict")
            total_bytes += nbytes
        if total_bytes <= 0:
            raise RuntimeError("llamacpp-tts: stream produced no audio")
        logger.info("llamacpp-tts: streamed %d chunk(s), %d pcm bytes (%.1fs), model=%s",
                    len(chunks), total_bytes, total_bytes / (rate * 2), model)
        return {"sample_rate": rate, "channels": 1, "bits": bits}

    def _synthesize_chunk(self, text: str, url: str, body_base: dict, api_key: str,
                          timeout: float, frame_limit_s: float) -> bytes:
        body = dict(body_base)
        body["input"] = text
        audio = self._post(url, body, api_key, timeout)
        _, pcm, byte_rate = _wav_pcm(audio)
        seconds = len(pcm) / byte_rate
        if seconds >= frame_limit_s:
            raise RuntimeError(
                f"llamacpp-tts: chunk reached the n_predict frame limit ({seconds:.1f}s >= {frame_limit_s:.1f}s) — "
                f"lower tts.llamacpp-tts.chunk_chars or raise n_predict")
        return audio

    def synthesize(
        self, text: str, output_path: str, *, voice: Optional[str] = None,
        model: Optional[str] = None, speed: Optional[float] = None,
        format: str = "mp3", **extra: Any,
    ) -> str:
        if not text or not text.strip():
            raise ValueError("llamacpp-tts: empty text")
        if speed is not None and float(speed) != 1.0:
            logger.debug("llamacpp-tts: local server does not accept speed=%s; ignoring", speed)

        cfg = _section()
        base_url = str(cfg.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        url = base_url + ("" if base_url.endswith("/v1") else "/v1") + "/audio/speech"
        model = str(model or cfg.get("model") or DEFAULT_MODEL)
        api_key = str(cfg.get("api_key") or "").strip()
        chunk_chars = _validated_int(cfg, "chunk_chars", 200, CHUNK_CHARS_RANGE)
        timeout = float(cfg.get("timeout") or 300)
        body, frame_limit_s = _speech_body(cfg, model, voice, stream=False)
        chunks = _split_text(text, chunk_chars)
        parts = [self._synthesize_chunk(c, url, body, api_key, timeout, frame_limit_s) for c in chunks]
        wav = parts[0] if len(parts) == 1 else _concat_wav(parts)

        # Deliver in the container the dispatcher asked for; the server only gives WAV.
        target_ext = os.path.splitext(output_path)[1].lower() or f".{str(format).lower()}"
        if target_ext == ".wav":
            with open(output_path, "wb") as fh:
                fh.write(wav)
            return output_path

        ffmpeg = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
        if not ffmpeg:
            raise RuntimeError(
                f"llamacpp-tts: server emits WAV only, but the target is {target_ext} and ffmpeg was not found "
                f"— install ffmpeg or set tts.output_format to wav")
        tmp_wav = output_path + ".llamacpp-tts-src.wav"
        try:
            with open(tmp_wav, "wb") as fh:
                fh.write(wav)
            codec_args: list[str] = []
            if target_ext in (".mp3",):
                codec_args = ["-c:a", "libmp3lame", "-q:a", "2"]
            elif target_ext in (".ogg", ".opus"):
                codec_args = ["-c:a", "libopus", "-b:a", "64k"]
            proc = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", tmp_wav, *codec_args, output_path],
                capture_output=True, text=True, timeout=120)
            if proc.returncode != 0 or not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
                raise RuntimeError(f"llamacpp-tts: ffmpeg transcode failed: {(proc.stderr or '').strip()[:300]}")
        finally:
            if os.path.exists(tmp_wav):
                os.remove(tmp_wav)
        return output_path


def register(ctx) -> None:
    from .dashboard.tts_agent import register_tools

    ctx.register_tts_provider(LlamaCppTTSProvider())
    register_tools(ctx)
    ctx.register_skill("voice", Path(__file__).parent / "skills" / "voice" / "SKILL.md",
                       description="Manage llama.cpp TTS nodes, models and local reference voices.")
    ctx.register_skill("expressive-speech", Path(__file__).parent / "skills" / "expressive-speech" / "SKILL.md",
                       description="Use English expressive speech cues with compatible Fish-profile models.")
    logger.info("TTS agent provider registered: revision=%s pid=%s", PROVIDER_REVISION, os.getpid())
