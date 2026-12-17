# llama.cpp TTS for Hermes

Local text-to-speech integration for [Hermes Agent](https://hermes-agent.nousresearch.com/docs/) through llama.cpp-compatible speech APIs, with desktop settings, reference voices, and conversational controls.

| New UI | Classic UI |
|:---:|:---:|
| ![New UI status bar](docs/screenshots/new-status.webp) | ![Classic UI status bar](docs/screenshots/classic-status.webp) |
| ![New UI settings](docs/screenshots/new-settings.webp) | ![Classic UI settings](docs/screenshots/classic-settings.webp) |

*Anonymized screenshots from an earlier layout; the current plugin name, paths, and controls may differ.*

## Features

- **API & model selection** — Connect to local or trusted remote speech servers.
- **Voice management** — Select, preview, rename, annotate, and clone reference voices.
- **Streaming audio** — Listen while generating, with WAV fallback on compatible servers.
- **Fish Audio integration** — Import authorized public preview samples; no Fish Audio API key is currently required.
- **Agent controls** — Manage models, voices, and synthesis settings through chat.
- **Expressive speech** — English performance cues for compatible Fish-profile models.

## Model Compatibility

| Profile | Capabilities |
|---|---|
| Basic | Standard WAV speech synthesis |
| Fish / Drama-3 | Reference voices, streaming, and additional synthesis parameters |

The server must support the selected profile. Drama-3 is the default; S2 Pro compatibility is inferred and has not been tested live.

## Getting Started

**Requirements:** Hermes Agent with plugin support, a running compatible speech API (`/v1/audio/speech`), and FFmpeg/ffprobe for reference audio processing. Hermes Desktop is optional.

Download this repository and run:

```bash
python install.py
hermes plugins enable llamacpp-tts
hermes config set tts.provider llamacpp-tts
```

Restart the Agent. In Desktop, enable **llama.cpp TTS** under **Capabilities → Plugins**, then click the microphone icon.

- **API endpoint:** e.g. `http://127.0.0.1:9932`
- **Example model:** [Drama-3 GGUF](https://huggingface.co/ggml-org/drama-3-GGUF) (`ggml-org/drama-3-GGUF:Q4_K_M`)

Enter your server address, click **Refresh**, choose a model, then **Apply** and **Play**. For headless use, see the configuration guide.

Use a trusted server: speech requests can contain your text and active reference audio.

## Agent Skills

The bundled `llamacpp-tts:voice` skill supports natural language commands.

> Show available speech models.
>
> List my voices.
>
> Switch to voice 2.
>
> Restore the default voice.
>
> Rename voice 1 to Narrator.

The bundled `llamacpp-tts:expressive-speech` skill also guides emotion, delivery, and pauses on compatible Fish-profile models. For example: “Read this in a warm, relaxed voice.”

No separate skill installation is required.

## Documentation

- [Configuration & API](docs/configuration.md) — settings, model profiles, voice management, and native tools.
- [Development & Troubleshooting](docs/development.md) — manual installation, updates, diagnostics, and tests.

## Responsible Use

Only import and use voices you have permission to use. Publicly available Fish Audio previews do not grant unrestricted cloning or redistribution rights. See the [Fish Audio Terms of Use](https://fish.audio/terms/).

This is an independent, unofficial project and is not affiliated with Fish Audio, Hermes Agent, or llama.cpp.
