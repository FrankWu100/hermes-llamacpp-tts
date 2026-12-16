"""Drama-3 local TTS provider for Hermes — llama.cpp / LMM Router OpenAI-compatible endpoint.

Speaks Fish Audio's Drama-3 model **locally** through an OpenAI-compatible
``POST {base_url}/v1/audio/speech`` endpoint (default: LlamaModelManager Router at
``http://127.0.0.1:9932``). Stdlib only; ffmpeg is used solely to transcode the
server's WAV output when the delivery target wants another container.

Self-contained Python — no dependency on the older PowerShell scripts. The body
fields, voice-state file and chunking limits stay compatible with them, so
``dvoice``/VoiceManager interop keeps working when roots/state are shared.

Config (``tts.drama3-local`` namespace — everything has a working default)::

    tts:
      provider: drama3-local
      drama3-local:
        base_url: http://127.0.0.1:9932      # any OpenAI-compatible TTS server
        model: ggml-org/drama-3-GGUF:Q4_K_M  # the Fish model as served locally
        api_key: ""                          # Bearer token; leave empty for local router
        n_predict: 2048                      # 512..3072 — frame budget per chunk
        seed: 42                             # 0..4294967295
        chunk_chars: 200                     # 40..500 — sentence-aware split size
        timeout: 300                         # seconds; a sleeping model can take ~30s to wake
        voice_state_file: "%LOCALAPPDATA%/Drama3-Tools/selected-voice.json"
        voice_roots: ["<HERMES_HOME>/voices/drama3-local"]  # plugin-owned default; override to point elsewhere
        # Explicit reference-voice override (wins over the state file):
        # speaker_ref_audio: C:/Users/Frank/voices/<id>/reference.mp3
        # speaker_ref_text: "transcript..."        (or speaker_ref_text_file: path)
        # Raw passthrough — merged into every request body, wins over the above:
        # extra_body: {temperature: 0.7}

Voice resolution order per call:

1. ``voice`` kwarg (dispatcher passes top-level ``tts.voice``): a file path, a
   voice-id directory under ``voice_roots`` (``<id>/reference.mp3`` + ``reference.txt``),
   or ``"none"`` to force the model's default voice.
2. Config ``speaker_ref_audio`` / ``speaker_ref_text[_file]``.
3. ``voice_state_file`` (dvoice's selected-voice.json; ``Mode: none`` = default voice).
4. Nothing → request without ``speaker_ref_*`` (server default voice).

The server only emits WAV; non-wav targets are transcoded with ffmpeg.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from typing import Any, Optional

try:  # plugin runtime always has Hermes importable; keep standalone probes working
    from agent.tts_provider import TTSProvider
except ImportError:  # pragma: no cover
    TTSProvider = object  # type: ignore[assignment,misc]

logger = logging.getLogger("drama3_local")


class StreamNotSupported(RuntimeError):
    """The router rejected the pcm + stream_format request (older router build)."""

DEFAULT_BASE_URL = "http://127.0.0.1:9932"
DEFAULT_MODEL = "ggml-org/drama-3-GGUF:Q4_K_M"
DEFAULT_STATE_FILE = os.path.join("%LOCALAPPDATA%", "Drama3-Tools", "selected-voice.json")


def _default_voice_root() -> str:
    """Plugin-owned reference-voice storage under the Hermes home.

    Self-contained by design: no dependency on ~/voices or the PowerShell-era
    Documents/Voice folders. Point ``tts.drama3-local.voice_roots`` at your
    own folders (e.g. the legacy ``~/voices``) to change the location."""
    home = (os.environ.get("HERMES_HOME", "").strip()
            or os.path.join(os.path.expanduser("~"), ".hermes"))
    return os.path.join(home, "voices", "drama3-local")


DEFAULT_VOICE_ROOTS = (_default_voice_root(),)
N_PREDICT_RANGE = (512, 3072)
SEED_RANGE = (0, 4294967295)
CHUNK_CHARS_RANGE = (40, 500)
# Drama-3 frame budget: n_predict tokens x 2048
# samples/token at 44100 Hz — a chunk whose audio reaches this was truncated.
SAMPLES_PER_TOKEN = 2048
SAMPLE_RATE = 44100
_FRAME_SLACK = 0.15

# Sentence-boundary punctuation for chunk splitting (mirrors Split-Drama3Text).
_BOUNDARY = re.compile(r"[。！？!?；;\n]|\.(?=\s|$)")


def _expand(path: str) -> str:
    return os.path.expanduser(os.path.expandvars(str(path)))


def _section() -> dict:
    """The ``tts.drama3-local`` config namespace ({} when absent or unreadable)."""
    try:
        from hermes_cli.config import load_config
        cfg = load_config()
    except Exception:
        return {}
    tts = cfg.get("tts") if isinstance(cfg, dict) else None
    sec = tts.get("drama3-local") if isinstance(tts, dict) else None
    return sec if isinstance(sec, dict) else {}


def _validated_int(cfg: dict, key: str, default: int, bounds: tuple[int, int]) -> int:
    raw = cfg.get(key)
    value = int(raw) if raw is not None else default
    lo, hi = bounds
    if not lo <= value <= hi:
        raise ValueError(f"drama3-local: {key}={value} out of range ({lo}..{hi}) — fix tts.drama3-local.{key}")
    return value


# ---------------------------------------------------------------- WAV handling

def _wav_chunks(data: bytes):
    """Yield ``(name, payload)`` for each RIFF chunk; raise when not a WAV."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise RuntimeError("drama3-local: server response is not a WAV file")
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
        raise RuntimeError("drama3-local: WAV missing fmt/data chunk or has zero byte rate")
    return fmt, pcm, byte_rate


def _concat_wav(parts: list[bytes]) -> bytes:
    """Concatenate same-format WAV PCM payloads (all chunks come from one server)."""
    fmts, pcms = [], []
    for part in parts:
        fmt, pcm, _ = _wav_pcm(part)
        fmts.append(fmt)
        pcms.append(pcm)
    if any(f != fmts[0] for f in fmts[1:]):
        raise RuntimeError("drama3-local: chunk WAV formats differ; cannot merge without ffmpeg")
    pcm = b"".join(pcms)
    fmt = fmts[0]
    body = b"WAVE" + b"fmt " + len(fmt).to_bytes(4, "little") + fmt \
        + b"data" + len(pcm).to_bytes(4, "little") + pcm
    return b"RIFF" + (len(body) + 4).to_bytes(4, "little") + body


# ---------------------------------------------------------------- text chunking

def _split_text(text: str, limit: int) -> list[str]:
    """Sentence-aware split at <= *limit* chars (same rules as Split-Drama3Text)."""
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
    # 1. per-call voice kwarg
    voice = (voice_kwarg or "").strip()
    if voice.lower() == "none":
        return None, None, "voice=none"
    if voice:
        candidate = _expand(voice)
        if os.path.isfile(candidate):
            audio_path = candidate
            transcript_path = os.path.splitext(audio_path)[0] + ".txt"
            if not os.path.isfile(transcript_path):
                transcript_path = os.path.join(os.path.dirname(audio_path), "reference.txt")
        else:
            audio_path = None
            for root in cfg.get("voice_roots") or DEFAULT_VOICE_ROOTS:
                ref = os.path.join(_expand(root), voice, "reference.mp3")
                if os.path.isfile(ref):
                    audio_path = ref
                    break
            if audio_path is None:
                raise RuntimeError(
                    f"drama3-local: voice '{voice}' not found as a file or as <voice_root>/{voice}/reference.mp3 "
                    f"(roots: {cfg.get('voice_roots') or DEFAULT_VOICE_ROOTS})")
        transcript_path = os.path.splitext(audio_path)[0] + ".txt"
        if not os.path.isfile(transcript_path):
            sibling = os.path.join(os.path.dirname(audio_path), "reference.txt")
            transcript_path = sibling if os.path.isfile(sibling) else transcript_path
        if not os.path.isfile(transcript_path):
            raise RuntimeError(f"drama3-local: no reference transcript next to {audio_path} (expected .txt/reference.txt)")
        with open(audio_path, "rb") as fh:
            return fh.read(), _read_transcript(transcript_path), f"voice:{voice}"

    # 2. explicit config override
    ref_audio = cfg.get("speaker_ref_audio")
    if ref_audio:
        ref_audio = _expand(ref_audio)
        if not os.path.isfile(ref_audio):
            raise RuntimeError(f"drama3-local: speaker_ref_audio not found: {ref_audio}")
        text = cfg.get("speaker_ref_text")
        if not text:
            text_file = cfg.get("speaker_ref_text_file")
            if text_file:
                text = _read_transcript(text_file)
        if not text or not str(text).strip():
            raise RuntimeError("drama3-local: speaker_ref_audio needs speaker_ref_text or speaker_ref_text_file")
        with open(ref_audio, "rb") as fh:
            return fh.read(), str(text).strip(), "config:speaker_ref_audio"

    # 3. dvoice state file
    state_file = _expand(cfg.get("voice_state_file") or DEFAULT_STATE_FILE)
    if os.path.isfile(state_file):
        try:
            with open(state_file, "rb") as fh:
                state = json.loads(fh.read().decode("utf-8-sig"))
        except Exception as exc:
            raise RuntimeError(f"drama3-local: cannot parse voice state file {state_file}: {exc}") from exc
        if str(state.get("Mode", "")).lower() == "none":
            return None, None, "state:mode=none"
        audio_path, transcript_path = state.get("Audio"), state.get("Transcript")
        if not audio_path or not os.path.isfile(_expand(audio_path)):
            raise RuntimeError(f"drama3-local: selected reference voice missing/incomplete ({audio_path}) — run dvoice to pick one")
        if not transcript_path or not os.path.isfile(_expand(transcript_path)):
            raise RuntimeError(f"drama3-local: selected reference transcript missing ({transcript_path}) — run dvoice to pick one")
        with open(_expand(audio_path), "rb") as fh:
            return fh.read(), _read_transcript(transcript_path), f"state:{state.get('Title') or state.get('Name') or state_file}"

    return None, None, "default"


# ---------------------------------------------------------------- provider

class Drama3LocalTTSProvider(TTSProvider):
    """Fish Drama-3 GGUF served by a local llama.cpp-style OpenAI-compatible router."""

    streams_pcm = False

    @property
    def name(self) -> str:
        return "drama3-local"

    @property
    def display_name(self) -> str:
        return "Drama-3 Local (llama.cpp router)"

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
        """Offline voice list: state-file voice first, then <voice_root>/<id>/reference.mp3 dirs."""
        out: list[dict] = []
        seen: set[str] = set()
        cfg = _section()
        state_file = _expand(cfg.get("voice_state_file") or DEFAULT_STATE_FILE)
        if os.path.isfile(state_file):
            try:
                with open(state_file, "rb") as fh:
                    state = json.loads(fh.read().decode("utf-8-sig"))
                vid = str(state.get("Name") or state.get("Id") or "")
                if vid and vid not in seen:
                    seen.add(vid)
                    out.append({"id": vid, "display": str(state.get("Title") or vid)})
            except Exception:
                pass
        for root in cfg.get("voice_roots") or DEFAULT_VOICE_ROOTS:
            root_dir = _expand(root)
            if not os.path.isdir(root_dir):
                continue
            for entry in sorted(os.listdir(root_dir)):
                if entry in seen:
                    continue
                if os.path.isfile(os.path.join(root_dir, entry, "reference.mp3")):
                    seen.add(entry)
                    out.append({"id": entry, "display": entry})
        return out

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
            raise RuntimeError(f"drama3-local: HTTP {exc.code} from {url}: {detail}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError(
                f"drama3-local: cannot reach {url} ({exc.reason}) — is the LMM router running?") from None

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
            raise ValueError("drama3-local: empty text")
        cfg = _section()
        base_url = str(cfg.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        url = base_url + ("" if base_url.endswith("/v1") else "/v1") + "/audio/speech"
        model = str(model or cfg.get("model") or DEFAULT_MODEL)
        api_key = str(cfg.get("api_key") or "").strip()
        n_predict = _validated_int(cfg, "n_predict", 2048, N_PREDICT_RANGE)
        seed = _validated_int(cfg, "seed", 42, SEED_RANGE)
        chunk_chars = _validated_int(cfg, "chunk_chars", 200, CHUNK_CHARS_RANGE)
        timeout = float(cfg.get("timeout") or 300)

        audio_ref, ref_text, _source = _resolve_reference(cfg, voice)
        body: dict[str, Any] = {
            "model": model,
            "response_format": "pcm",
            "stream_format": "audio",
            "n_predict": n_predict,
            "seed": seed,
        }
        if audio_ref is not None:
            body["speaker_ref_b64"] = base64.b64encode(audio_ref).decode("ascii")
            body["speaker_ref_text"] = ref_text
        extra_body = cfg.get("extra_body")
        if isinstance(extra_body, dict):
            body.update(extra_body)  # raw passthrough wins

        frame_limit_s = n_predict * SAMPLES_PER_TOKEN / SAMPLE_RATE - _FRAME_SLACK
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
                        f"drama3-local: router rejected pcm/stream_format (HTTP {exc.code})") from None
                raise RuntimeError(
                    f"drama3-local: HTTP {exc.code} from {url} during stream") from None
            except urllib.error.URLError as exc:
                raise RuntimeError(
                    f"drama3-local: cannot reach {url} ({exc.reason}) — is the LMM router running?") from None
            seconds = nbytes / (rate * 2)  # mono 16-bit
            if seconds >= frame_limit_s:
                raise RuntimeError(
                    f"drama3-local: chunk reached the n_predict frame limit ({seconds:.1f}s >= {frame_limit_s:.1f}s) — "
                    f"lower tts.drama3-local.chunk_chars or raise n_predict")
            total_bytes += nbytes
        if total_bytes <= 0:
            raise RuntimeError("drama3-local: stream produced no audio")
        logger.info("drama3-local: streamed %d chunk(s), %d pcm bytes (%.1fs), model=%s",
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
                f"drama3-local: chunk reached the n_predict frame limit ({seconds:.1f}s >= {frame_limit_s:.1f}s) — "
                f"lower tts.drama3-local.chunk_chars or raise n_predict")
        return audio

    def synthesize(
        self, text: str, output_path: str, *, voice: Optional[str] = None,
        model: Optional[str] = None, speed: Optional[float] = None,
        format: str = "mp3", **extra: Any,
    ) -> str:
        if not text or not text.strip():
            raise ValueError("drama3-local: empty text")
        if speed is not None and float(speed) != 1.0:
            logger.debug("drama3-local: local server does not accept speed=%s; ignoring", speed)

        cfg = _section()
        base_url = str(cfg.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        url = base_url + ("" if base_url.endswith("/v1") else "/v1") + "/audio/speech"
        model = str(model or cfg.get("model") or DEFAULT_MODEL)
        api_key = str(cfg.get("api_key") or "").strip()
        n_predict = _validated_int(cfg, "n_predict", 2048, N_PREDICT_RANGE)
        seed = _validated_int(cfg, "seed", 42, SEED_RANGE)
        chunk_chars = _validated_int(cfg, "chunk_chars", 200, CHUNK_CHARS_RANGE)
        timeout = float(cfg.get("timeout") or 300)

        audio_ref, ref_text, voice_source = _resolve_reference(cfg, voice)
        body: dict[str, Any] = {
            "model": model,
            "response_format": "wav",  # the local server only emits WAV
            "n_predict": n_predict,
            "seed": seed,
        }
        if audio_ref is not None:
            body["speaker_ref_b64"] = base64.b64encode(audio_ref).decode("ascii")
            body["speaker_ref_text"] = ref_text
        extra_body = cfg.get("extra_body")
        if isinstance(extra_body, dict):
            body.update(extra_body)  # raw passthrough wins over everything above

        frame_limit_s = n_predict * SAMPLES_PER_TOKEN / SAMPLE_RATE - _FRAME_SLACK
        chunks = _split_text(text, chunk_chars)
        logger.info("drama3-local: %d chunk(s), model=%s voice=%s n_predict=%s seed=%s",
                    len(chunks), model, voice_source, n_predict, seed)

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
                f"drama3-local: server emits WAV only, but the target is {target_ext} and ffmpeg was not found "
                f"— install ffmpeg or set tts.output_format to wav")
        tmp_wav = output_path + ".drama3-src.wav"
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
                raise RuntimeError(f"drama3-local: ffmpeg transcode failed: {(proc.stderr or '').strip()[:300]}")
        finally:
            if os.path.exists(tmp_wav):
                os.remove(tmp_wav)
        return output_path


def register(ctx) -> None:
    ctx.register_tts_provider(Drama3LocalTTSProvider())
