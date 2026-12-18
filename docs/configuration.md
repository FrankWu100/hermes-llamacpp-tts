# Configuration & API

[Back to README](../README.md)

## Model Profiles

| Model profile | Desktop controls | Speech request |
|---|---|---|
| Basic (default for unknown IDs) | Model, preview text, WAV playback, chunk size | `model`, `input`, `response_format: wav` and an optional named preset |
| Fish | Basic controls plus reference voices, Add voice, Fish Audio import, streaming, frame budget and seed | Adds `n_predict` and `seed`, plus `speaker_ref_b64` and `speaker_ref_text` when using a reference |

The plugin recognizes Drama-3 and S2 Pro by model ID. [Drama-3 GGUF](https://huggingface.co/ggml-org/drama-3-GGUF) is the default. S2 Pro support is inferred from the request format and has not been tested on a live server. The server must implement the selected profile.

## Configure a Speech Node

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

### Desktop Behavior

The dialog shows the node you are editing. The status bar tracks the applied node. An unknown offline node has an empty picker. A previously reached node can show its last successful list while offline, with Apply and synthesis disabled. Cached IDs are stored per node under `<HERMES_HOME>/plugin-data/llamacpp-tts/nodes/`. Once a compatible model is available, its controls appear immediately. Apply the node and model before sending a preview.

The voice row has Play (synthesized preview), waveform (original reference), and pencil (edit) actions. During a preview, the active action and the main Play button become Stop. Stop ends local playback and polling; the speech server may finish its already-started job.

Use the pencil beside a reference voice to edit its custom name or note. Save the edit independently of Apply. Custom values replace the displayed title and description; clearing a field restores its original. The change does not select the voice or modify its reference audio or transcript.

Switching to Basic keeps your Fish selection on disk and excludes the clip, transcript and Fish parameters from speech requests. Switching back restores the selection. Only use a trusted node because it receives your input and any active reference.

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

The default directory is `<HERMES_HOME>/voices/llamacpp-tts/<voice_id>/`. Each voice contains one `reference.mp3` or `reference.wav`, a UTF-8 `reference.txt` transcript and `voice.json` metadata (title, description, tags, languages and source; optional `custom_name` and `custom_note` override the displayed title and description). Selection is stored by ID in `<HERMES_HOME>/plugin-data/llamacpp-tts/selected-voice.json`. Existing voice folders and selection files in this format are reused unchanged when updating.

Select a voice (◐) and click **Play** in **Voice preview** to preview it with your text in Stream or WAV mode. **Apply** saves it as the active voice (●). Click the pending row again, or select the active row, to cancel the selection. The row Play and waveform buttons synthesize that voice or play its original clip. When the speech node is offline, the local voice library remains available for Fish models; synthesis is disabled until the node is online.

The main dialog keeps connection, voices and preview visible. **Advanced settings** opens the synthesis parameters and copyable voice storage location. Closing with unapplied settings asks whether to discard them; adding, editing, favoriting and removing library voices are independent of Apply.

Use the star next to a voice to favorite it. Favorites appear above other reference voices without changing the active selection; Default voice stays at the top. The voice list reserves five rows (including Default) and scrolls when there are more voices. Real rows have subtle separators; unused space has a faint theme-aware background. The gear opens voice settings. **Remove** opens a separate confirmation with two choices:

- **Remove voice only** (default): remove the voice from the current profile's list, keeping its local reference audio, transcript and metadata.
- **Remove voice and local files**: delete the dedicated voice folder's standard files. This option is available only in the profile's default plugin-managed storage; external roots, linked/shared files, explicitly configured reference files and folders containing unexpected files are protected. If active, the removed voice falls back to Default voice.

Favorites and removed voice IDs are stored separately in `<HERMES_HOME>/plugin-data/llamacpp-tts/voice-library.json`. Re-importing an existing removed Fish voice restores it without overwriting its files. For a removed local clone, restore it manually by removing its ID from the `removed` array in this file while Hermes is stopped.

Use **Add voice** to open the separate add/import dialog. Choose **Clone from audio** to create a reference voice from your own audio and matching transcript. The sample button auditions the picked file before creation (local dashboard conversion to WAV if needed; no speech-node request and no library write). The dialog remembers the last-used method. Selecting after adding stages the new voice; click Apply in the main window to activate it.

To import a public reference sample from Fish Audio, if you have the necessary permissions:

1. In **Add voice**, choose **Import from Fish Audio** and select **Browse voices** to open the [Fish Audio Voice Library](https://fish.audio/app/voice-library/).
2. Paste a voice ID or voice page URL and select **Look up**.
3. Listen to the public reference sample if desired. Confirm your rights and permissions, then select **Import voice**.
4. The imported voice is staged in the main dialog. Click **Apply** to make it active.

The plugin fetches public metadata and downloads the existing preview sample from the returned media URL. Public lookup, sample audition and import currently work without a Fish Audio API key; access may change. Audition and import use the first sample with audio and a transcript; sample downloads are limited to 8 MB. Re-importing reuses a complete local reference pair and restores the voice to the list, even if it was previously removed. A legacy folder missing metadata is completed without downloading the audio again. An incomplete reference pair is downloaded again as a matched audio/transcript pair; conflicting old files are preserved in a `.fish-import-backup-*` directory inside the voice folder. Linked/shared files are protected, and folders containing backups remain protected from permanent deletion in the UI. Import only reports success after the voice is selectable.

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

## Agent Controls

The bundled `llamacpp-tts:voice` skill uses two tools in the `llamacpp_tts` toolset. Enable the plugin in the active Hermes profile and start a fresh session. Desktop can stay closed. If the tools are unavailable, check the toolset for that platform in `hermes tools`. The plugin requires Hermes with plugin skills and `ConfigStore.active().patch_keys` support.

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

### Expressive Speech

The bundled [`llamacpp-tts:expressive-speech` skill](../skills/expressive-speech/SKILL.md) guides the Agent in writing speech with 43 reference cues and short English, free-form performance instructions. It checks the active provider and Fish profile before adding cues, retains the current model and voice, and uses Hermes's existing TTS tool. Basic or unknown models receive plain speech; the skill does not switch to another provider.

The spoken text may be in any supported language. Example:

```text
[warm and gentle] 早安！今天有幾件事要提醒你。
[excited] All tests passed!
```

The local Drama-3 comparison showed a difference for `[whispering]`; other cues and free-form descriptions are not guaranteed. Paired angle-bracket tags, speaker markers, and phoneme tags are excluded from this skill. Long text is still split by the existing engine; use short sentences and keep cues next to their words.

Loading the skill guides requested expressive speech; it does not automatically inject cues into every voice reply or change the TTS engine.
