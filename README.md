# llama.cpp TTS for Hermes

Local text-to-speech integration for [Hermes Agent](https://hermes-agent.nousresearch.com/docs/) through llama.cpp-compatible speech APIs, with desktop settings, reference voices, and conversational controls.

| New UI | Classic UI |
|:---:|:---:|
| ![New UI status bar](docs/screenshots/new-status.webp) | ![Classic UI status bar](docs/screenshots/classic-status.webp) |
| ![New UI settings](docs/screenshots/new-settings.webp) | ![Classic UI settings](docs/screenshots/classic-settings.webp) |

*Anonymized screenshots from an earlier layout; the current plugin name, paths, and controls may differ.*

## Features

- **API & model selection** — Connect to local or trusted remote speech servers.
- **Voice management** — Select, favorite, preview, rename, annotate, remove, and clone reference voices.
- **Streaming audio** — Listen while generating, with WAV fallback on compatible servers.
- **Fish Audio integration** — Listen to and import authorized public preview samples; no Fish Audio API key is currently required.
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

### Option 1 — Git installation (recommended)

```bash
hermes plugins install FrankWu100/hermes-llamacpp-tts --no-enable
```

For later updates, use:

```bash
hermes plugins update llamacpp-tts
```

### Option 2 — Manual installation

[Download the ZIP](https://github.com/FrankWu100/hermes-llamacpp-tts/archive/refs/heads/main.zip), extract it, then run from the extracted directory:

```bash
python install.py
```

To update a manual installation, download the latest files and run the installer again. See the [migration notes](docs/development.md#installation-and-updates) when switching to Git installation.

### Enable and configure (both methods)

```bash
hermes plugins enable llamacpp-tts
hermes config set tts.provider llamacpp-tts
```

Restart the Agent or start a fresh session after the plugin is loaded. In Desktop, enable **llama.cpp TTS** under **Capabilities → Plugins**, then click the microphone icon.

After an update, reload the plugin through Hermes (toggle it off and on if needed). If the UI and backend revisions still differ, restart the Gateway and Desktop (especially on older Hermes releases). See [runtime diagnostics](docs/development.md#runtime-diagnostics).

Enter your API endpoint, click **Refresh**, choose a model, then **Apply** and **Play**.

For CLI-only use, configure the endpoint and model directly:

```bash
hermes config set tts.llamacpp-tts.base_url http://127.0.0.1:9932
hermes config set tts.llamacpp-tts.model "ggml-org/drama-3-GGUF:Q4_K_M"
```

Replace these examples with your server address and model ID. The default model is [Drama-3 GGUF](https://huggingface.co/ggml-org/drama-3-GGUF).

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
