"""Run both tool handlers against a temporary profile and mocked Hermes config store."""

from pathlib import Path
import io
import importlib.util
import json
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from dashboard import tts_agent as agent

C = agent.C


class AgentTools(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.config = {"tts": {"provider": "llamacpp-tts", "llamacpp-tts": {
            "model": "drama3-a", "base_url": "http://localhost:9932", "extra_body": {"keep": True}}}}
        self.cfg = self.config["tts"]["llamacpp-tts"]
        self.store = Mock()

        def save(*, set_keys):
            for key, value in set_keys.items():
                self.assertTrue(key.startswith("tts.llamacpp-tts."))
                self.cfg[key.split(".")[-1]] = value

        self.store.patch_keys.side_effect = save
        store_module = ModuleType("hermes_cli.config_store")
        store_module.ConfigStore = Mock()
        store_module.ConfigStore.active.return_value = self.store
        self.discovery = Mock(side_effect=lambda *args, **kw: io.BytesIO(json.dumps({
            "data": [{"id": "drama3-a"}, {"id": "drama3-b"}, {"id": "generic"},
                     {"id": "stt", "output_modalities": ["text"]}]}).encode()))
        for p in [patch.dict(sys.modules, {"hermes_cli.config_store": store_module}),
                  patch.object(C, "_tts_cfg", return_value=self.config["tts"]),
                  patch.object(C, "_read_raw_llamacpp", return_value=self.cfg),
                  patch.object(C._impl(), "_home", return_value=home),
                  patch.object(C.urllib.request, "urlopen", self.discovery)]:
            p.start()
            self.addCleanup(p.stop)
        self.root = Path(C._clone_root())
        for vid, title in [("v1", "小安"), ("v2", "Sample"), ("v3", "Sample")]:
            folder = self.root / vid
            folder.mkdir(parents=True)
            (folder / "voice.json").write_text(json.dumps({"title": title, "tags": ["calm"]}))
            (folder / "reference.mp3").write_bytes(b"ID3")
            (folder / "reference.txt").write_text("private transcript")
        ctx = Mock()
        agent.register_tools(ctx)
        self.handlers = {c.kwargs["name"]: c.kwargs["handler"] for c in ctx.register_tool.call_args_list}

    def get(self, action, **args):
        return json.loads(self.handlers["llamacpp_tts_get"]({"action": action, **args}, task_id="test"))

    def apply(self, **args):
        return json.loads(self.handlers["llamacpp_tts_set"](args))

    def test_get_and_select(self):
        self.cfg["api_key"] = "secret-value"
        voices = self.get("voices")
        self.discovery.assert_not_called()
        self.assertEqual(len(voices["voices"]), 4)
        self.assertEqual(voices["voices"][0]["id"], "none")
        self.assertEqual([row["number"] for row in voices["voices"]], [0, 1, 2, 3])
        self.assertTrue(voices["voices"][0]["current"])
        self.assertFalse(voices["voices"][0]["requires_reference"])
        self.assertNotIn(str(self.root), str(voices))
        self.assertNotIn("private transcript", str(voices))
        self.assertNotIn("secret-value", str(self.get("status")))
        self.assertEqual(self.apply(voice_id="小安")["selected"]["id"], "v1")
        self.assertEqual(self.get("status")["selected"]["title"], "小安")
        self.assertEqual([row["id"] for row in self.get("voices")["voices"] if row["current"]], ["v1"])
        self.assertEqual(self.apply(voice_id="Default (no reference)")["selected"]["mode"], "none")
        self.assertTrue(self.get("voices")["voices"][0]["current"])
        self.store.patch_keys.assert_not_called()

    def test_custom_voice_metadata(self):
        path = self.root / "v1" / "voice.json"
        original = {"title": "原始名稱", "description": "原始說明", "tags": ["calm"],
                    "source": {"type": "fish", "rights_acknowledged": True}}
        path.write_text(json.dumps(original), encoding="utf-8")
        self.assertTrue(self.apply(voice_id="v1")["ok"])
        state = Path(C._state_file()).read_bytes()
        self.discovery.reset_mock()
        self.discovery.side_effect = OSError("offline")
        with patch.object(C, "_notify_change") as notify:
            result = self.apply(edit_voice={"voice_id": "v1", "custom_name": " Studio ",
                                            "custom_note": "  My note  "})
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["voice"]["title"], "Studio")
            self.assertEqual(result["voice"]["description"], "My note")
            self.assertEqual(result["voice"]["original_title"], original["title"])
            notify.assert_called_once()
            row = next(v for v in self.get("voices")["voices"] if v["id"] == "v1")
            self.assertTrue(row["current"])
            self.assertEqual(row["title"], "Studio")
            self.assertEqual(row["description"], "My note")
            self.assertEqual(C._current_selection()["title"], "Studio")
            self.assertEqual(Path(C._state_file()).read_bytes(), state)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                             {**original, "custom_name": "Studio", "custom_note": "My note"})
            self.assertEqual((path.parent / "reference.mp3").read_bytes(), b"ID3")
            self.assertEqual((path.parent / "reference.txt").read_text(), "private transcript")
            result = self.apply(edit_voice={"voice_id": "v1", "custom_name": "  "})
            self.assertTrue(result["ok"])
            self.assertEqual(result["voice"]["title"], original["title"])
            self.assertEqual(result["voice"]["description"], "My note")
            self.assertTrue(self.apply(edit_voice={"voice_id": "v1", "custom_note": ""})["ok"])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), original)
            self.assertEqual(notify.call_count, 3)
            for edit in [
                {"voice_id": "none", "custom_name": "Default"},
                {"voice_id": "missing", "custom_note": "Missing"},
                {"voice_id": "v1", "custom_name": "X" * 81},
                {"voice_id": "v1", "custom_note": "X" * 501},
                {"voice_id": "v1", "custom_name": None},
                {"voice_id": "v1", "title": "Overwrite"},
                {"voice_id": "v1"},
                {"voice_id": "../v1", "custom_name": "Invalid"},
            ]:
                self.assertFalse(self.apply(edit_voice=edit)["ok"], edit)
            self.assertFalse(self.apply(edit_voice={"voice_id": "v1", "custom_name": "New"}, seed=1)["ok"])
            self.assertEqual(notify.call_count, 3)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), original)
        self.discovery.assert_not_called()
        self.store.patch_keys.assert_not_called()

    def test_desktop_voice_metadata_route(self):
        from dashboard import tts_voices
        router = Mock()
        routes = {}
        router.post = lambda path: lambda fn: routes.setdefault(path, fn)
        router.get = lambda path: lambda fn: routes.setdefault(path, fn)
        tts_voices.setup(router, C)
        self.assertTrue(routes["/voice_metadata"]({"id": "v2", "custom_name": "Narrator"})["ok"])
        self.assertEqual(next(v for v in routes["/voices"]()["voices"] if v["id"] == "v2")["title"], "Narrator")
        self.assertEqual(next(v for v in self.get("voices")["voices"] if v["id"] == "v2")["title"], "Narrator")
        self.assertFalse(routes["/voice_metadata"]({"id": "none", "custom_name": "No"})["ok"])
        self.discovery.assert_not_called()
        self.assertIsNone(C._read_state())

    def test_batch_and_list(self):
        url = "http://127.0.0.1:9930/v1"
        models = self.get("models", base_url=url)
        self.assertEqual(len(models["models"]), 3)
        self.assertEqual(self.cfg["base_url"], "http://localhost:9932")
        result = self.apply(base_url=url, model="3-b", voice_id="v3", seed=14, chunk_chars=120)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["settings"]["model"], "drama3-b")
        self.assertEqual(result["selected"]["id"], "v3")
        self.assertEqual(result["settings"]["seed"], 14)
        self.store.patch_keys.assert_called_once()
        self.assertEqual(self.cfg["extra_body"], {"keep": True})

    def test_rejections_before_mutation(self):
        for args, kind in [
            ({"model": "drama3"}, "ambiguous"),
            ({"model": "drama3-b", "voice_id": "Sample"}, "ambiguous"),
            ({"voice_id": "missing"}, "not_found"),
            ({"model": "stt"}, "not_found"),
            ({"model": "generic", "voice_id": "v1"}, "unsupported"),
            ({"model": "generic", "seed": 4}, "unsupported"),
            ({"model": "drama3-b", "seed": -1, "voice_id": "v2"}, "validation"),
            ({"chunk_chars": True}, "validation"),
            ({"api_key": "x"}, "validation"),
            ({"base_url": "http://name:secret@example.org"}, "validation"),
        ]:
            with self.subTest(args=args):
                self.assertEqual(self.apply(**args)["kind"], kind)
        self.store.patch_keys.assert_not_called()
        self.assertIsNone(C._read_state())

    def test_remote_confirmation(self):
        remote = "https://speech.example.org"
        self.apply(voice_id="v1")
        self.assertEqual(self.apply(base_url=remote)["kind"], "confirmation_required")
        self.assertEqual(self.apply(base_url=remote, confirm_remote="wrong")["kind"], "confirmation_required")
        self.store.patch_keys.assert_not_called()
        self.assertTrue(self.apply(base_url=remote, confirm_remote=remote)["ok"])
        self.assertEqual(self.apply(voice_id="v2")["kind"], "confirmation_required")
        self.assertEqual(C._current_selection()["id"], "v1")

    def test_offline_cached(self):
        self.get("models")
        self.discovery.side_effect = OSError()
        self.assertTrue(self.get("models")["cached"])
        self.assertEqual(self.apply(model="generic")["kind"], "offline")
        self.store.patch_keys.assert_not_called()

    def test_basic_keeps_selection_and_override_is_explicit(self):
        self.apply(voice_id="v1")
        result = self.apply(model="generic")
        self.assertEqual(result["selected"]["mode"], "basic")
        self.assertEqual(result["saved_reference"]["id"], "v1")
        self.assertEqual(self.apply(model="drama3-a")["selected"]["id"], "v1")
        self.cfg["speaker_ref_audio"] = "/private/path"
        self.assertEqual(self.apply(voice_id="v2")["kind"], "override")
        self.assertEqual(self.get("status")["selected"]["mode"], "config_override")

    def test_write_failure_keeps_voice(self):
        self.apply(voice_id="v1")
        self.store.patch_keys.side_effect = OSError("confidential")
        result = self.apply(model="drama3-b", voice_id="v2")
        self.assertFalse(result["ok"])
        self.assertNotIn("confidential", str(result))
        self.assertEqual(C._current_selection()["id"], "v1")

    def test_saved_selection_notifies_desktop_in_same_profile(self):
        from dashboard import tts_status
        # Independent module instance, as used by the dashboard's plugin loader.
        spec = importlib.util.spec_from_file_location("separate_dashboard_common", C.__file__)
        desktop = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(desktop)
        route = {}
        router = Mock()
        router.get = lambda path: lambda fn: route.setdefault(path, fn)
        tts_status.setup(router, desktop)
        observed = []
        events = ModuleType("hermes_cli.plugin_events")

        def broadcast(plugin, event, payload):
            self.assertEqual((plugin, event, payload), ("llamacpp-tts", "settings.changed", {}))
            observed.append(route["/status"]())

        events.broadcast_plugin_event = Mock(side_effect=broadcast)
        with patch.dict(sys.modules, {"hermes_cli.plugin_events": events}), \
                patch.object(desktop, "_tts_cfg", return_value=self.config["tts"]), \
                patch.object(desktop._impl(), "_home", return_value=C._impl()._home()):
            first = self.apply(voice_id="v1")
            self.assertTrue(first["ok"])
            self.assertEqual(observed[-1]["selected"]["id"], "v1")
            self.assertEqual(first["selection_file"], observed[-1]["selection_file"])
            result = self.apply(voice_id="none")
            self.assertTrue(result["ok"])
            self.assertEqual(observed[-1]["selected"], {"mode": "none"})
            self.assertEqual(result["selection_file"], observed[-1]["selection_file"])
            self.assertEqual(events.broadcast_plugin_event.call_count, 2)
            self.apply(voice_id="missing")
            self.assertEqual(events.broadcast_plugin_event.call_count, 2)
            self.assertTrue(self.apply(seed=37)["ok"])
            self.assertEqual(observed[-1]["settings"]["seed"], 37)

    def test_read_failure_does_not_report_default(self):
        path = Path(C._state_file())
        path.parent.mkdir(parents=True)
        path.write_text("invalid json")
        self.assertFalse(self.get("status")["ok"])
        self.assertFalse(self.get("voices")["ok"])
