# Development & Troubleshooting

[Back to README](../README.md) · [Configuration & API](configuration.md)

## Installation and Updates

### Git-managed installation

Use Hermes's native plugin commands from the desired profile:

```sh
hermes plugins install FrankWu100/hermes-llamacpp-tts --no-enable
hermes plugins enable llamacpp-tts
hermes config set tts.provider llamacpp-tts
```

The installer may preserve the previous enable state when replacing an existing plugin; explicitly enable it afterwards. For updates, run `hermes plugins check-updates` and `hermes plugins update llamacpp-tts`. A new session may be required to load updated Python tools and skills. If Hermes has already detected an update for this Git-managed plugin, Voice settings shows an **Update** button that opens the native Plugins page and focuses this package. The plugin reads Hermes's cached result for the active profile through its existing status request; it does not initiate update checks or install updates. Missing or unsupported cache/navigation capabilities simply hide the button.

If migrating from a manual installation, back up the previous plugin directory outside the active `plugins/` directory before installing from Git. Keep the existing Hermes configuration, `voices/llamacpp-tts/` and `plugin-data/llamacpp-tts/`. Do not mix the manual installer with an existing Git-managed installation.

### Manual installation

From the extracted repository directory, run:

```sh
python install.py
hermes plugins enable llamacpp-tts
```

The installer uses `HERMES_HOME` when set. Otherwise it uses `%LOCALAPPDATA%\hermes` on Windows or `~/.hermes` on macOS and Linux. For another profile, run `python install.py --home "<profile directory>"` and enable the plugin in that same profile. Running the installer again updates plugin files and preserves settings and voices.

For manual installation, copy `__init__.py`, `plugin.yaml`, `dashboard/`, `desktop/` and `skills/` together into `<HERMES_HOME>/plugins/llamacpp-tts/`. The plugin registers its bundled skills. No separate global skill installation is needed.

Restart Hermes Desktop and enable **llama.cpp TTS** under **Capabilities → Plugins**. If the earlier Drama-3 plugin is still enabled, disable it to avoid duplicate microphone buttons.

## Agent Tool Discovery

If the skill is visible but the tools are missing, run `python install.py --check` from the extracted release to compare the installed files. Pass `--home` to target the same profile as the Agent. Check that `dashboard/tts_agent.py` exists and `register(ctx)` in the installed `__init__.py` calls `register_tools(ctx)`. Check `hermes plugins list` for the current plugin version and two registered tools. Restart the Agent/gateway and open a new session after updating. If the plugin loads but discovery still omits the tools, enable the `llamacpp_tts` toolset for that platform with `hermes tools`. Native tool registrations are in the plugin, so searching only the Hermes core repository does not verify their presence.

## Desktop Synchronization

After a successful settings or voice change, the plugin broadcasts a Hermes event and Desktop refreshes immediately. Opening settings also refreshes. The existing 15/30-second polling remains as a fallback for separate processes or missed events. For profile troubleshooting, the status tool reports the selection file path; compare it with the active Desktop profile's Hermes home. Unsaved edits stay in the dialog. Configuration and voice selection are separate writes. If an update fails, check status before retrying.

## Development

```text
__init__.py          # Hermes TTS provider
plugin.yaml          # Plugin manifest
dashboard/           # Modular settings, voices, cloud import and preview backend
desktop/plugin.js    # Desktop settings UI; no build step required
skills/              # Bundled voice control and expressive speech skills
tests/               # Regression tests
```

Frontend changes can hot-reload. Modern Hermes handles API remounts itself; the plugin does not force a reload. On older Hermes versions (including 0.23.4), an already mounted backend may keep its old Python modules. If toggling the plugin in **Capabilities → Plugins** does not clear a revision mismatch, restart Gateway and Desktop, then start a new Agent session to load provider/tools updates.

## Runtime diagnostics

Installation and runtime versions are different checks:

- `hermes plugins list` reports the installed manifest; `python install.py --check` verifies disk files.
- The existing Desktop status request reports its embedded frontend revision to the backend. `/status` returns the loaded Dashboard config module revision, PID, load time (Unix seconds), and last selected config writer in `runtime`; the existing warning area shows a revision mismatch or missing marker. A mismatch is advisory, not a feature lock; API contract checks still gate unsupported features.
- `llamacpp_tts_get({"action":"status"})` reports the Agent tools and shared config revisions, PID, load time, and last selected writer in `runtime`. The Agent provider registration has its own revision log; compare its PID rather than assuming the Agent and Dashboard share a process.
- In Hermes logs, search for `TTS dashboard loaded`, `TTS frontend/backend`, `TTS agent provider registered`, `TTS agent tools registered`, `TTS config writer selected`, or `TTS settings write failed`. Writer is `not_used` until the runtime attempts a settings write. The frontend marker is client-reported and diagnostic only.

All release markers are embedded in the respective loaded code; keep them synchronized with `plugin.yaml` (the regression test checks this). Never derive the loaded revision from the current on-disk manifest. Diagnostics neither add polling nor restart any process.

Configuration capability detection prefers native `ConfigStore.patch_keys()`; older Hermes can use its native merged `save_config()` with lock checks. This fallback is isolated in `dashboard/tts_common.py` and can be removed when the old API is no longer supported. A modern write failure never retries through the legacy writer.

## Tests

Run Hermes's native diagnostic command from the repository, if available:

```sh
hermes plugins doctor . --ci
```

Run the regression tests from the plugin directory:

```bash
python -m unittest discover -s tests -v
node tests/test_dialog.cjs
node tests/test_playback.cjs
```
