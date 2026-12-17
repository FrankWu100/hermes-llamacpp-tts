---
name: llamacpp-tts
description: Configure and troubleshoot the Hermes llama.cpp TTS plugin, choose an API speech model, preview speech, or switch a local reference voice.
---

# llama.cpp TTS

Use the active Hermes profile. Read only the relevant settings under `tts.llamacpp-tts` and avoid displaying secrets. Use the existing Hermes speech tool for synthesis. Speech-to-text and microphone capture are separate features.

## Connect and preview

1. Check that `llamacpp-tts` is enabled. Use `hermes config set tts.provider llamacpp-tts` when the user wants to make it the active provider.
2. In Desktop, open 🎙 → Voice settings. Enter the trusted server URL, click Refresh, choose the exact model ID, then Apply. From the CLI use `hermes config set tts.llamacpp-tts.model "<id>"`. Confirm the saved value.
3. Check `GET /v1/models` for IDs. An omitted output modality means unknown. An audio listing alone does not guarantee speech synthesis. Preview a short sentence with Play and confirm a valid WAV response before troubleshooting streaming.
4. A new server receives the text and, for a selected Fish reference, the clip and transcript. Confirm the destination before using private content.

## Choose a voice

- Basic models use WAV and chunking. If a model requires a preset, use the server-documented name in `preset_voices` keyed by the exact model ID.
- Drama-3 and S2 Pro IDs enable Fish controls. For an opaque alias, verify that the server accepts `speaker_ref_b64` and `speaker_ref_text` before setting its `model_profiles` entry to `fish`. Use `basic` to disable these extensions.
- Use ▶ to preview a voice and ♪ to hear its source. Select the desired row, then Apply. Choose Default voice to clear the selection. A basic model leaves the saved reference untouched.
- For an authorized clip, use Add voice with the matching transcript. For Fish Audio imports, let the user review the source and confirm permissions in the dialog. Never infer permission from public visibility or acknowledge rights on the user's behalf.

## Diagnose

- Missing model list: check the node URL, model ID and model output type. A server can support speech without a health endpoint.
- Missing reference: check `voice.json`, `reference.txt` and `reference.mp3` or `reference.wav` under the configured voice root. Do not overwrite an existing folder.
- Truncated Fish output: lower `chunk_chars` or increase `n_predict` up to 3072. For streaming errors try WAV. For conversion errors check ffmpeg and ffprobe.
- Reload Python changes by toggling the plugin in Capabilities → Plugins. Report which checks were actually performed.
