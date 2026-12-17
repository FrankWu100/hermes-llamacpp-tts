"""Config write compatibility with the modern and Hermes 0.23.4 native APIs."""

import copy
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, call, patch

from dashboard import tts_agent, tts_common as C, tts_settings


class ConfigCompatibility(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.yaml"
        self.initial = {
            "model": {"default": "chat-model"},
            "tts": {"provider": "llamacpp-tts", "llamacpp-tts": {
                "model": "drama3-a", "seed": 42, "extra_body": {"keep": True}},
                "other-provider": {"voice": "keep"}},
        }
        self.write(self.initial)
        config = ModuleType("hermes_cli.config")
        config.get_config_path = lambda: self.path
        config.load_config = self.read
        config._exit_if_key_managed = self.guard = Mock()
        config.save_config = self.legacy = Mock(side_effect=self.legacy_save)
        store = ModuleType("hermes_cli.config_store")
        store.ConfigStore = Mock()
        self.modern = Mock(side_effect=self.modern_save)
        store.ConfigStore.active.return_value.patch_keys = self.modern
        self.store = store
        yaml = ModuleType("hermes_yaml")
        yaml.safe_load = json.loads  # JSON is a YAML subset; exercise disk verification.
        self.notify = Mock()
        for p in [
            patch.dict(sys.modules, {"hermes_cli.config": config,
                                    "hermes_cli.config_store": store,
                                    "hermes_yaml": yaml}),
            patch.object(C, "_notify_change", self.notify),
            patch.object(C, "_CONFIG_WRITER", "not_used"),
        ]:
            p.start()
            self.addCleanup(p.stop)

    def read(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def write(self, value):
        self.path.write_text(json.dumps(value), encoding="utf-8")

    def legacy_save(self, config, *, merge_existing, preserve_keys):
        self.assertTrue(merge_existing)
        out = self.read()
        # Stub only the native API's merge contract, not its internal implementation.
        def merge(dst, src):
            for key, value in src.items():
                if isinstance(value, dict):
                    merge(dst.setdefault(key, {}), value)
                else:
                    dst[key] = value
        merge(out, config)
        self.write(out)

    def modern_save(self, *, set_keys):
        out = self.read()
        for dotted, value in set_keys.items():
            tts, plugin, key = dotted.split(".")
            out.setdefault(tts, {}).setdefault(plugin, {})[key] = value
        self.write(out)

    def desktop_apply(self, payload):
        routes = {}
        router = Mock()
        router.get = lambda path: lambda fn: routes.setdefault(("GET", path), fn)
        router.post = lambda path: lambda fn: routes.setdefault(("POST", path), fn)
        tts_settings.setup(router, C)
        return routes["POST", "/settings"](payload)

    def legacy_only(self):
        return patch.dict(sys.modules, {"hermes_cli.config_store": None})

    def test_modern_preferred_and_single_write(self):
        result = self.desktop_apply({"model": "drama3-b", "seed": 43})
        self.assertTrue(result["ok"], result)
        self.assertEqual(C._runtime_info("dashboard")["config_writer"], "modern")
        self.modern.assert_called_once_with(set_keys={
            "tts.llamacpp-tts.model": "drama3-b", "tts.llamacpp-tts.seed": 43})
        self.legacy.assert_not_called()
        self.guard.assert_not_called()
        expected = copy.deepcopy(self.initial)
        expected["tts"]["llamacpp-tts"].update(model="drama3-b", seed=43)
        self.assertEqual(self.read(), expected)
        self.notify.assert_called_once()

    def test_legacy_preserves_other_settings_and_explicit_defaults(self):
        with self.legacy_only():
            result = self.desktop_apply({"base_url": "http://127.0.0.1:9932", "seed": 42})
        self.assertTrue(result["ok"], result)
        self.assertEqual(C._runtime_info("dashboard")["config_writer"], "legacy")
        self.legacy.assert_called_once_with(
            {"tts": {"llamacpp-tts": {"base_url": "http://127.0.0.1:9932", "seed": 42}}},
            merge_existing=True,
            preserve_keys={("tts", "llamacpp-tts", "base_url"), ("tts", "llamacpp-tts", "seed")})
        self.guard.assert_has_calls([call("tts.llamacpp-tts.base_url", "set"),
                                     call("tts.llamacpp-tts.seed", "set")])
        self.modern.assert_not_called()
        expected = copy.deepcopy(self.initial)
        expected["tts"]["llamacpp-tts"]["base_url"] = "http://127.0.0.1:9932"
        self.assertEqual(self.read(), expected)
        self.notify.assert_called_once()

    def test_legacy_first_install_single_speech_model(self):
        # No provider-specific subsection yet; one discovered speech model is applied.
        self.write({"model": {"default": "chat-model"}, "tts": {"provider": "llamacpp-tts"}})
        with self.legacy_only():
            result = self.desktop_apply({"base_url": "http://127.0.0.1:9932",
                                         "model": "vladshup/drama3-apex-gguf:25TIGHT",
                                         "seed": 43, "chunk_chars": 200, "n_predict": 2048})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["settings"]["model"], "vladshup/drama3-apex-gguf:25TIGHT")
        self.assertEqual(self.read()["tts"]["llamacpp-tts"]["seed"], 43)
        self.assertEqual(self.read()["tts"]["provider"], "llamacpp-tts")
        self.legacy.assert_called_once()
        self.notify.assert_called_once()

    def test_agent_uses_same_legacy_writer(self):
        node = {"ok": True, "online": True, "cached": False,
                "models": [{"id": "drama3-a", "audio": True, "profile": "fish"}]}
        with self.legacy_only(), patch.object(C, "_probe_router", return_value=node), \
                patch.object(C, "_selection_snapshot", return_value={
                    "selected": {"mode": "none"}, "selection_file": "test-selection.json"}):
            result = json.loads(tts_agent._handler(tts_agent._set, tts_agent._SET)({"seed": 43}))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["settings"]["seed"], 43)
        self.assertEqual(result["runtime"]["config_writer"], "legacy")
        self.assertEqual(result["runtime"]["role"], "agent")
        self.legacy.assert_called_once()
        self.notify.assert_called_once()

    def test_incomplete_modern_api_uses_legacy_before_any_write(self):
        self.store.ConfigStore = type("ConfigStore", (), {"active": Mock()})
        result = C._save_settings({"seed": 43})
        self.assertTrue(result["ok"], result)
        self.store.ConfigStore.active.assert_not_called()
        self.legacy.assert_called_once()

    def test_modern_failure_never_retries_legacy_and_logs_safely(self):
        self.modern.side_effect = PermissionError("private config values")
        with self.assertLogs("llamacpp_tts", "ERROR") as captured:
            result = self.desktop_apply({"seed": 43})
        self.assertFalse(result["ok"])
        self.assertEqual(result["kind"], "write")
        self.assertIn("PermissionError", "\n".join(captured.output))
        self.assertIn("_write_config_patch", "\n".join(captured.output))
        self.assertNotIn("private config values", "\n".join(captured.output))
        self.assertEqual(self.read(), self.initial)
        self.legacy.assert_not_called()
        self.notify.assert_not_called()

    def test_modern_dependency_failure_is_not_api_absence(self):
        exc = ModuleNotFoundError("missing dependency", name="some_dependency")
        with patch.object(C.importlib, "import_module", side_effect=exc), \
                self.assertLogs("llamacpp_tts", "ERROR"):
            result = C._save_settings({"seed": 43})
        self.assertFalse(result["ok"])
        self.legacy.assert_not_called()
        self.notify.assert_not_called()

    def test_legacy_checks_all_locks_before_write(self):
        self.guard.side_effect = [None, SystemExit(1)]
        with self.legacy_only(), self.assertLogs("llamacpp_tts", "ERROR"):
            result = self.desktop_apply({"seed": 43, "chunk_chars": 120})
        self.assertFalse(result["ok"])
        self.assertEqual(self.guard.call_count, 2)
        self.legacy.assert_not_called()
        self.notify.assert_not_called()
        self.assertEqual(self.read(), self.initial)

    def test_legacy_unsupported_writer_does_not_try_direct_disk_write(self):
        self.legacy.side_effect = TypeError("unsupported kwargs")
        with self.legacy_only(), self.assertLogs("llamacpp_tts", "ERROR"):
            result = C._save_settings({"seed": 43})
        self.assertFalse(result["ok"])
        self.legacy.assert_called_once()
        self.notify.assert_not_called()
        self.assertEqual(self.read(), self.initial)

    def test_legacy_verification_failure_never_notifies(self):
        self.legacy.side_effect = None  # Native API didn't persist the requested setting.
        with self.legacy_only(), self.assertLogs("llamacpp_tts", "ERROR"):
            result = self.desktop_apply({"seed": 43})
        self.assertFalse(result["ok"])
        self.assertIn("verify", result["message"])
        self.notify.assert_not_called()

    def test_invalid_batch_performs_no_write(self):
        with self.legacy_only():
            result = self.desktop_apply({"seed": 43, "n_predict": 1})
        self.assertEqual(result["kind"], "validation")
        self.guard.assert_not_called()
        self.legacy.assert_not_called()
        self.modern.assert_not_called()
        self.notify.assert_not_called()
