"""Loaded revision diagnostics are independent of the installed manifest and API gates."""

import os
from pathlib import Path
import re
import tempfile
import sys
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from dashboard import tts_agent, tts_common as C, tts_status


class RuntimeDiagnostics(unittest.TestCase):
    def status_route(self, common):
        router = Mock()
        routes = {}
        router.get = lambda path: lambda fn: routes.setdefault(path, fn)
        tts_status.setup(router, common)
        return routes["/status"]

    def common(self, with_runtime=True):
        fields = ["_tts_cfg", "_effective_settings", "_probe_router",
                  "_selection_snapshot", "PLUGIN_NAME"]
        if with_runtime:
            fields.append("_runtime_info")
        common = Mock(spec=fields)
        common.PLUGIN_NAME = C.PLUGIN_NAME
        common._tts_cfg.return_value = {"provider": C.PLUGIN_NAME}
        common._effective_settings.return_value = {
            "base_url": "http://127.0.0.1:9932", "model": "speech", "profile": "basic"}
        common._probe_router.return_value = {"online": True, "models": []}
        common._selection_snapshot.return_value = {"selected": {}, "selection_file": "test"}
        if with_runtime:
            common._runtime_info.side_effect = C._runtime_info
        return common

    def test_release_markers_match_installed_manifest(self):
        root = Path(C.__file__).resolve().parents[1]
        manifest = (root / "plugin.yaml").read_text(encoding="utf-8")
        version = re.search(r"^version: (\S+)$", manifest, re.M)[1]
        self.assertEqual(version, C.RUNTIME_REVISION)
        self.assertEqual(version, tts_agent.AGENT_REVISION)
        self.assertEqual(version, C._impl().PROVIDER_REVISION)
        frontend = (root / "desktop/plugin.js").read_text(encoding="utf-8")
        self.assertEqual(version, re.search(r"const FRONTEND_REVISION = '([^']+)'", frontend)[1])

    def test_loaded_revision_does_not_follow_disk_manifest(self):
        before = C._runtime_info("dashboard")
        with tempfile.TemporaryDirectory() as folder, patch.object(C, "ROOT", Path(folder)):
            (Path(folder) / "plugin.yaml").write_text("version: 99.99.99\n", encoding="utf-8")
            self.assertEqual(C._runtime_info("dashboard"), before)
        self.assertEqual(before["pid"], os.getpid())
        self.assertIsInstance(before["loaded_at"], float)

    def test_dashboard_reports_runtime_and_logs_reported_frontend_once(self):
        common = self.common()
        route = self.status_route(common)
        with self.assertLogs("llamacpp_tts", "INFO") as captured:
            first = route("0.3.7")
            repeated = route("0.3.7")
            second = route("0.3.8")
            route()
            route("0.3.8\ninvalid")
        self.assertEqual(first["api"], tts_status.API_VERSION)
        self.assertEqual(first["runtime"], C._runtime_info("dashboard"))
        self.assertEqual(first["runtime"], repeated["runtime"])
        self.assertEqual(first["runtime"], second["runtime"])
        self.assertEqual(len(captured.output), 2)
        self.assertIn("reported_frontend=0.3.7", captured.output[0])
        self.assertIn("dashboard_revision=" + C.RUNTIME_REVISION, captured.output[0])
        self.assertIn("pid=" + str(os.getpid()), captured.output[0])
        self.assertIn("reported_frontend=0.3.8", captured.output[1])
        self.assertNotIn("invalid", "\n".join(captured.output))

    def test_partial_reload_reports_unknown_without_breaking_status(self):
        common = self.common(with_runtime=False)
        route = self.status_route(common)
        result = route()
        self.assertTrue(result["ok"])
        self.assertEqual(result["runtime"]["pid"], os.getpid())
        self.assertIsNone(result["runtime"]["revision"])
        self.assertEqual(result["runtime"]["config_writer"], "unknown")

    def test_update_uses_native_cached_result_and_current_profile_only(self):
        constants = ModuleType("hermes_constants")
        constants.get_hermes_home = Mock(return_value=Path("profile-a"))
        cadence = ModuleType("hermes_cli.plugins_cadence")
        cadence.snapshot_installs = Mock(return_value={"llamacpp-tts": {"revision": "installed"}})
        cadence.cached_git_updates = Mock(return_value={"llamacpp-tts": "new-revision"})
        cadence.run_checks = Mock(side_effect=AssertionError("must not check for updates"))
        route = self.status_route(self.common())
        with patch.dict(sys.modules, {"hermes_constants": constants,
                                      "hermes_cli.plugins_cadence": cadence}):
            self.assertIs(route()["plugin_update_available"], True)
            cadence.snapshot_installs.assert_called_once_with(Path("profile-a") / "plugins")
            cadence.cached_git_updates.assert_called_once_with(cadence.snapshot_installs.return_value)
            constants.get_hermes_home.return_value = Path("profile-b")
            cadence.cached_git_updates.return_value = {"other-plugin": "new-revision"}
            self.assertIs(route()["plugin_update_available"], False)
            cadence.snapshot_installs.assert_called_with(Path("profile-b") / "plugins")
            cadence.cached_git_updates.return_value = {"llamacpp-tts": ""}
            self.assertIs(route()["plugin_update_available"], False)
            cadence.cached_git_updates.side_effect = OSError("cache unreadable")
            self.assertTrue(route()["ok"])
            self.assertIs(route()["plugin_update_available"], False)
        cadence.run_checks.assert_not_called()

    def test_update_capability_absent_is_silent(self):
        constants = ModuleType("hermes_constants")
        constants.get_hermes_home = Mock()
        # An older Hermes may ship the module but not the native cache reader.
        old_cadence = ModuleType("hermes_cli.plugins_cadence")
        with patch.dict(sys.modules, {"hermes_constants": constants,
                                      "hermes_cli.plugins_cadence": old_cadence}):
            result = self.status_route(self.common())()
            self.assertTrue(result["ok"])
            self.assertIs(result["plugin_update_available"], False)
        constants.get_hermes_home.assert_not_called()

    def test_agent_runtime_distinguishes_tools_and_config_revision(self):
        with patch.object(C, "_CONFIG_WRITER", "legacy"):
            info = tts_agent._agent_runtime()
        self.assertEqual(info["role"], "agent")
        self.assertEqual(info["tools_revision"], tts_agent.AGENT_REVISION)
        self.assertEqual(info["revision"], C.RUNTIME_REVISION)
        self.assertEqual(info["pid"], os.getpid())
        self.assertEqual(info["config_writer"], "legacy")
