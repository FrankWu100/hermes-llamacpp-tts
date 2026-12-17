# llama.cpp TTS for Hermes

Choose a speech model from a llama.cpp-compatible API and use it for [Hermes Agent](https://hermes-agent.nousresearch.com/docs/) speech synthesis. The optional Desktop dialog provides model selection and audio previews. The plugin bundles the `llamacpp-tts:voice` skill for controlling speech settings in conversation.

| Model profile | Desktop controls | Speech request |
|---|---|---|
| Basic (default for unknown IDs) | Model, preview text, WAV playback, chunk size | `model`, `input`, `response_format: wav` and an optional named preset |
| Fish | Basic controls plus reference voices, Add voice, Fish Audio import, streaming, frame budget and seed | Adds `n_predict` and `seed`, plus `speaker_ref_b64` and `speaker_ref_text` when using a reference |

The plugin recognizes Drama-3 and S2 Pro by model ID. [Drama-3 GGUF](https://huggingface.co/ggml-org/drama-3-GGUF) is the default. S2 Pro support is inferred from the request format and has not been tested on a live server. The server must implement the selected profile.

## Requirements

- Hermes with plugin support.
- A local llama.cpp or compatible server providing `POST /v1/audio/speech` with WAV output.
- Hermes Desktop for the optional settings dialog.
- `ffmpeg` and `ffprobe` for clip import, reference playback conversion, and non-WAV delivery formats.

## Installation

From the extracted repository directory, run:

```sh
python install.py
hermes plugins enable llamacpp-tts
```

The installer uses `HERMES_HOME` when set. Otherwise it uses `%LOCALAPPDATA%\hermes` on Windows or `~/.hermes` on macOS and Linux. For another profile, run `python install.py --home "<profile directory>"` and enable the plugin in that same profile. Running the installer again updates plugin files and preserves settings and voices.

For manual installation, copy `__init__.py`, `plugin.yaml`, `dashboard/`, `desktop/` and `skills/` together into `<HERMES_HOME>/plugins/llamacpp-tts/`. The plugin registers its bundled skill. No separate global skill installation is needed.

Restart Hermes Desktop and enable **llama.cpp TTS** under **Capabilities → Plugins**. If the earlier Drama-3 plugin is still enabled, disable it to avoid duplicate microphone buttons.

## Quick Start

Start a llama.cpp-compatible server with a speech model and make sure its `/v1/audio/speech` endpoint is available. The plugin connects to an existing server; it does not download models or launch the runtime.

```yaml
tts:
  provider: llamacpp-tts
  llamacpp-tts:
    base_url: http://127.0.0.1:9932
    model: ggml-org/drama-3-GGUF:Q4_K_M
```

Replace the example server address and model name with those used by your server.

You can also activate the provider from the CLI:

```bash
hermes config set tts.provider llamacpp-tts
```

In Hermes Desktop, click 🎙 → **Voice settings**, enter a node URL and click **Refresh**. Choose a model, click **Apply**, then **Play**. Refresh reads `GET /v1/models` and shows models with audio or unspecified output. Listing a model does not guarantee successful synthesis.

The dialog shows the node you are editing. The status bar tracks the applied node. An unknown offline node has an empty picker. A previously reached node can show its last successful list while offline, with Apply and synthesis disabled. Cached IDs are stored per node under `<HERMES_HOME>/plugin-data/llamacpp-tts/nodes/`. Once a compatible model is available, its controls appear immediately. Apply the node and model before sending a preview.

The voice row has Play (synthesized preview), waveform (original reference), and pencil (edit) actions. During a preview, the active action and the main Play button become Stop. Stop ends local playback and polling; the speech server may finish its already-started job.

Use the pencil beside a reference voice to edit its custom name or note. Save the edit independently of Apply. Custom values replace the displayed title and description; clearing a field restores its original. The change does not select the voice or modify its reference audio or transcript.

Switching to Basic keeps your Fish selection on disk and excludes the clip, transcript and Fish parameters from speech requests. Switching back restores the selection. Only use a trusted node because it receives your input and any active reference.

<details>
<summary>Earlier Desktop screenshots (New UI and Classic)</summary>

These anonymized examples show the earlier Fish layout. The plugin label and storage paths have changed. Basic mode hides the voice library.

| New UI | Classic |
|---|---|
| ![New status](docs/screenshots/new-status.webp) | ![Classic status](docs/screenshots/classic-status.webp) |
| ![New settings](docs/screenshots/new-settings.webp) | ![Classic settings](docs/screenshots/classic-settings.webp) |

</details>

## Agent controls

The bundled `llamacpp-tts:voice` skill uses two tools in the `llamacpp_tts` toolset. Enable the plugin in the active Hermes profile and start a fresh session. Desktop can stay closed. If the tools are unavailable, check the toolset for that platform in `hermes tools`. The plugin requires Hermes with plugin skills and `ConfigStore.active().patch_keys` support.

If the skill is visible but the tools are missing, run `python install.py --check` from the extracted release to compare the installed files. Pass `--home` to target the same profile as the Agent. Check that `dashboard/tts_agent.py` exists and `register(ctx)` in the installed `__init__.py` calls `register_tools(ctx)`. Check `hermes plugins list` for version 0.3.4 and two registered tools. Restart the Agent/gateway and open a new session after updating. If the plugin loads but discovery still omits the tools, enable the `llamacpp_tts` toolset for that platform with `hermes tools`. Native tool registrations are in the plugin, so searching only the Hermes core repository does not verify their presence.

| Ask Hermes | Tool | Example arguments |
|---|---|---|
| Which node, model and voice are active? | `llamacpp_tts_get` | `{"action":"status"}` |
| List speech models on port 9932 | `llamacpp_tts_get` | `{"action":"models","base_url":"http://127.0.0.1:9932"}` |
| List local voices and their tags | `llamacpp_tts_get` | `{"action":"voices"}` |
| Switch the node and model together | `llamacpp_tts_set` | `{"base_url":"http://127.0.0.1:9932","model":"ggml-org/drama-3-GGUF:Q4_K_M"}` |
| Use Sample 1 | `llamacpp_tts_set` | `{"voice_id":"Sample 1"}` |
| Rename or annotate Sample 1 | `llamacpp_tts_set` | `{"edit_voice":{"voice_id":"sample-1","custom_name":"Studio","custom_note":"Calm narration"}}` |
| Clear the Fish reference | `llamacpp_tts_set` | `{"voice_id":"none"}` |
| Use shorter chunks | `llamacpp_tts_set` | `{"chunk_chars":120}` |

Voice lists include a display number (0 = Default, 1–N = local voices), in addition to the persistent ID. Ask Hermes to choose a number from its last displayed list. Custom names and notes apply in both Desktop and Agent; send an empty string to restore an original field. Metadata edits work offline. Updates persist in the current profile. The tool checks the live model list, returns candidates for ambiguous names and leaves unspecified fields alone. It does not change the global TTS provider. A remote destination may require confirmation before use. Review the destination carefully because subsequent speech requests can include a private clip, transcript and credentials. Voice imports, cloning and deletion are outside these tools.

After a successful settings or voice change, the plugin broadcasts a Hermes event and Desktop refreshes immediately. Opening settings also refreshes. The existing 15/30-second polling remains as a fallback for separate processes or missed events. The status tool and the microphone tooltip include the selection file path for profile troubleshooting. Unsaved edits stay in the dialog. Configuration and voice selection are separate writes. If an update fails, check status before retrying.

## Configuration

Options under the `tts.llamacpp-tts` namespace:

| Key | Default | Description |
|---|---|---|
| `base_url` | `http://127.0.0.1:9932` | Local TTS server URL; change it to match your server. |
| `model` | `ggml-org/drama-3-GGUF:Q4_K_M` | Model ID as exposed by the server. |
| `n_predict` | `2048` | Fish generation frame budget per chunk (512–3072). |
| `seed` | `42` | Fish random seed. |
| `chunk_chars` | `200` | Text characters per chunk (40–500; 200 or fewer recommended for Chinese). |
| `timeout` | `300` | Request timeout in seconds; allows for a cold model start. |
| `voice_roots` | `<HERMES_HOME>/voices/llamacpp-tts` | Voice storage directories; supports multiple paths. |
| `clone_root` | First voice root | Destination for cloned or imported voices. |
| `extra_body` | — | Additional Fish parameters. Core request fields take precedence. |

Authenticated TTS servers can optionally use `tts.llamacpp-tts.api_key` for speech requests. Leave it unset or empty for normal local use. This option is not used by Fish Audio voice imports; authenticated desktop server discovery is not supported.

For custom router aliases, use exact IDs as keys. Both maps are optional.

```yaml
tts:
  llamacpp-tts:
    model_profiles:
      my-drama-alias: fish
      custom-speech: basic
    preset_voices:
      custom-speech: narrator
```

## Voice Management

The default directory is `<HERMES_HOME>/voices/llamacpp-tts/<voice_id>/`. Each voice contains one `reference.mp3` or `reference.wav`, a UTF-8 `reference.txt` transcript and `voice.json` metadata (title, description, tags, languages and source; optional `custom_name` and `custom_note` override the displayed title and description). Selection is stored by ID in `<HERMES_HOME>/plugin-data/llamacpp-tts/selected-voice.json`. This release uses a fresh namespace and library. Recreate voices in the new format. Existing folders are left untouched.

Select a voice (◐) and click **Play** below the list to preview it with your text. **Apply** saves it as the active voice (●). Click the pending row again to cancel the selection. The row Play and waveform buttons synthesize that voice or play its original clip.

Use **Add voice** to create a reference voice from your own audio and matching transcript.

To import a public reference sample from Fish Audio, if you have the necessary permissions:

1. Select **Browse voices** to open the [Fish Audio Voice Library](https://fish.audio/app/voice-library/).
2. Paste a voice ID or voice page URL and select **Look up**.
3. Confirm your rights and permissions, then select **Import voice**.
4. Select the imported voice in the voice list and click **Apply**.

The plugin fetches public metadata and downloads the existing preview sample from the returned media URL. Public lookup and import currently work without a Fish Audio API key; access may change. Existing local voice directories are never overwritten.

Imported voices record their source, the import time, and the user's rights acknowledgement in `voice.json`. The off-platform license is recorded as unknown; acknowledgement is not independent verification of permission.

### Disclaimer & Responsible Use

This is an independent, unofficial project and is not affiliated with Fish Audio. Fish Audio samples are generated previews, not original training recordings. Public availability does not imply permission for voice cloning, off-platform reuse, or redistribution. Only import and use voices you have the necessary rights and permissions to use. Users are responsible for complying with applicable laws and third-party terms, including the [Fish Audio Terms of Use](https://fish.audio/terms/).

## API Compatibility

Use a server root URL or one ending in `/v1`. The Basic profile uses WAV only. Fish previews can also stream PCM.

| Playback mode | Request parameters | Expected output |
|---|---|---|
| WAV | `response_format: wav` | WAV audio |
| Fish streaming | `response_format: pcm`, `stream_format: audio` | 16-bit little-endian PCM, mono, 44.1 kHz |

The desktop preview falls back to WAV if the server rejects streaming. Other delivery formats can be produced locally with `ffmpeg`. Streaming latency depends on the model, hardware, and server load.

## Development

```text
__init__.py          # Hermes TTS provider
plugin.yaml          # Plugin manifest
dashboard/           # Modular settings, voices, cloud import and preview backend
desktop/plugin.js    # Desktop settings UI; no build step required
skills/voice/ # Bundled setup and troubleshooting guide
tests/               # Regression tests
```

Frontend changes are hot-reloaded. To reload backend changes, disable and re-enable the plugin from **Capabilities → Plugins**.

Run the regression tests from the plugin directory:

```bash
python -m unittest discover -s tests -v
node tests/test_dialog.cjs
node tests/test_playback.cjs
```
