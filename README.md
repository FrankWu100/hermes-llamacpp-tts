# Drama-3 Local TTS for Hermes

A native local TTS provider for [Hermes Agent](https://hermes-agent.nousresearch.com/docs/) powered by [Fish Audio Drama-3 GGUF](https://huggingface.co/ggml-org/drama-3-GGUF). Generate speech through a llama.cpp-compatible server, manage reference voices, and preview streaming audio from the optional Hermes Desktop interface.

Local synthesis does not require a Fish Audio account or cloud API key. Online voice import is optional.

## Screenshots

Open **Voice settings** from the microphone icon in the Hermes Desktop status bar.

| New UI | Classic UI |
|:---:|:---:|
| <img src="docs/screenshots/new-status.webp" width="280" alt="New UI microphone status bar icon"> | <img src="docs/screenshots/classic-status.webp" width="280" alt="Classic UI microphone status bar icon"> |
| <img src="docs/screenshots/new-settings.webp" width="400" alt="Voice settings in the New UI"> | <img src="docs/screenshots/classic-settings.webp" width="400" alt="Voice settings in the Classic UI"> |

*Illustrative UI mockups based on actual screenshots; voice names, descriptions and the storage path are anonymized. Sample voices shown are not bundled with the plugin.*

## Features

**TTS engine**

- Local speech synthesis through an OpenAI-compatible `/v1/audio/speech` endpoint.
- Reference voice conditioning and sentence-aware text chunking.
- Configurable model, generation frame budget, seed, and request parameters.

**Optional desktop integration**

- Status bar microphone icon and a settings dialog with a single Apply button.
- Streaming audio previews that start playing before synthesis finishes, with WAV mode and automatic fallback when streaming is unsupported.
- Local voice library, synthesized previews, and original reference audio playback.
- Create reference voices using your own audio clips.
- Look up public Fish Audio voices by ID or URL and import their preview audio and transcripts after confirming usage rights.

## Requirements

- Hermes with plugin support.
- A local llama.cpp or compatible server serving Drama-3 GGUF with the required speech synthesis API.
- Hermes Desktop for the optional settings dialog.
- `ffmpeg` for audio normalization, reference playback conversion, and non-WAV delivery formats.

## Installation

1. Copy this directory to `~/.hermes/plugins/drama3-local/` (or the corresponding directory under your Hermes home).
2. Enable the plugin:

   ```bash
   hermes plugins enable drama3-local
   ```

   Alternatively, add `drama3-local` to `plugins.enabled` in your Hermes configuration.
3. For desktop integration, restart Hermes Desktop and enable **Capabilities → Plugins**. Desktop plugins are disabled by default.

## Quick Start

Start a llama.cpp-compatible server with Drama-3 GGUF and make sure its `/v1/audio/speech` endpoint is available. The plugin connects to an existing server; it does not download models or launch the runtime.

```yaml
tts:
  provider: drama3-local
  drama3-local:
    base_url: http://127.0.0.1:9932
    model: ggml-org/drama-3-GGUF:Q4_K_M
```

Replace the example server address and model name with those used by your server.

You can also activate the provider from the CLI:

```bash
hermes config set tts.provider drama3-local
```

In Hermes Desktop:

1. Click the microphone icon (🎙) to open **Voice settings**.
2. Enter the server URL, select the model, and click **Test** to check the connection.
3. Select a voice or leave **Default voice (no reference)** selected. Use ▶ to synthesize a preview or ♪ to listen to the reference audio.
4. Choose **Stream** or **WAV** for previews, adjust synthesis settings, and click **Apply** to save your changes.

## Configuration

Options under the `tts.drama3-local` namespace:

| Key | Default | Description |
|---|---|---|
| `base_url` | `http://127.0.0.1:9932` | Local TTS server URL; change it to match your server. |
| `model` | `ggml-org/drama-3-GGUF:Q4_K_M` | Model ID as exposed by the server. |
| `n_predict` | `2048` | Generation frame budget per chunk (512–3072). |
| `seed` | `42` | Random seed. |
| `chunk_chars` | `200` | Text characters per chunk (40–500; 200 or fewer recommended for Chinese). |
| `timeout` | `300` | Request timeout in seconds; allows for a cold model start. |
| `voice_roots` | `<HERMES_HOME>/voices/drama3-local` | Voice storage directories; supports multiple paths. |
| `clone_root` | First voice root | Destination for cloned or imported voices. |
| `extra_body` | — | Additional JSON fields merged into speech requests. |

Authenticated TTS servers can optionally use `tts.drama3-local.api_key` for speech requests. Leave it unset or empty for normal local use. This option is not used by Fish Audio voice imports; authenticated desktop server discovery is not supported.

## Voice Management

Each local voice is stored in its own directory:

```text
<voice_root>/
└── <voice_id>/
    ├── reference.mp3
    ├── reference.txt
    └── model.json
```

- `reference.mp3`: reference audio.
- `reference.txt`: matching transcript.
- `model.json`: voice metadata, including title, description, and tags.

Use **Add voice** to create a reference voice from your own audio and matching transcript.

To import a public reference sample from Fish Audio, if you have the necessary permissions:

1. Select **Browse voices** to open the [Fish Audio Voice Library](https://fish.audio/app/voice-library/).
2. Paste a voice ID or voice page URL and select **Look up**.
3. Confirm your rights and permissions, then select **Import voice**.
4. Select the imported voice in the voice list and click **Apply**.

The plugin fetches public metadata and downloads the existing preview sample from the returned media URL. Public lookup and import currently work without a Fish Audio API key; access may change. Existing local voice directories are never overwritten.

Imported voices record their source, the import time, and the user's rights acknowledgement in `model.json`. The off-platform license is recorded as unknown; acknowledgement is not independent verification of permission.

### Disclaimer & Responsible Use

This is an independent, unofficial project and is not affiliated with Fish Audio. Fish Audio samples are generated previews, not original training recordings. Public availability does not imply permission for voice cloning, off-platform reuse, or redistribution. Only import and use voices you have the necessary rights and permissions to use. Users are responsible for complying with applicable laws and third-party terms, including the [Fish Audio Terms of Use](https://fish.audio/terms/).

## API Compatibility

The local speech endpoint must support Drama-3 requests, including reference audio and transcript fields when using a selected voice.

| Playback mode | Request parameters | Expected output |
|---|---|---|
| WAV | `response_format: wav` | WAV audio |
| Streaming | `response_format: pcm`, `stream_format: audio` | 16-bit little-endian PCM, mono, 44.1 kHz |

The desktop preview falls back to WAV if the server rejects streaming. Other delivery formats can be produced locally with `ffmpeg`. Streaming latency depends on the model, hardware, and server load.

## Development

```text
__init__.py          # Hermes TTS provider
plugin.yaml          # Plugin manifest
dashboard/           # Modular settings, voices, cloud import and preview backend
desktop/plugin.js    # Desktop settings UI; no build step required
tests/               # Standard-library regression tests
```

Frontend changes are hot-reloaded. To reload backend changes, disable and re-enable the plugin from **Capabilities → Plugins**.

Run the regression tests from the plugin directory:

```bash
python -m unittest discover -s tests -v
```
