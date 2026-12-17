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

The installer may preserve the previous enable state when replacing an existing plugin; explicitly enable it afterwards. For updates, run `hermes plugins check-updates` and `hermes plugins update llamacpp-tts`. A new session may be required to load updated Python tools and skills.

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

Frontend changes are hot-reloaded. To reload backend changes, disable and re-enable the plugin from **Capabilities → Plugins**.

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
