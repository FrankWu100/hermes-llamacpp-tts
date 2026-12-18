import base64
import importlib.util
import sys
import io
import json
import os
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import wave

from dashboard import tts_common as common, tts_models, tts_voices

impl = common._impl()


def wav():
    data = io.BytesIO()
    with wave.open(data, "wb") as f:
        f.setparams((1, 2, 24000, 0, "NONE", ""))
        f.writeframes(bytes(48000))
    return data.getvalue()


class Profiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cfg = {"base_url": "http://localhost:9932/v1/"}
        for mod, name, value in [(impl, "_home", self.home), (impl, "_section", self.cfg),
                                 (common, "_llamacpp_cfg", self.cfg)]:
            mock = patch.object(mod, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        self.provider = impl.LlamaCppTTSProvider()
        self.routes = {}
        router = Mock()
        router.get = router.post = lambda path: lambda fn: self.routes.setdefault(path, fn)
        tts_models.setup(router, common)
        tts_voices.setup(router, common)

    def test_registration(self):
        ctx = Mock()
        from install import install
        root = install(self.home)
        spec = importlib.util.spec_from_file_location("test_tts_plugin", root / "__init__.py",
                                                      submodule_search_locations=[str(root)])
        plugin = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {spec.name: plugin}):
            spec.loader.exec_module(plugin)
            with self.assertLogs("llamacpp_tts", "INFO") as captured:
                plugin.register(ctx)
        self.assertIn("TTS agent provider registered: revision=" + plugin.PROVIDER_REVISION, "\n".join(captured.output))
        self.assertIn("TTS agent tools registered:", "\n".join(captured.output))
        self.assertEqual({c.kwargs["name"] for c in ctx.register_tool.call_args_list},
                         {"llamacpp_tts_get", "llamacpp_tts_set"})
        self.assertEqual(ctx.register_tts_provider.call_args.args[0].name, "llamacpp-tts")
        skills = {call.args[0]: call.args[1] for call in ctx.register_skill.call_args_list}
        self.assertEqual(set(skills), {"voice", "expressive-speech"})
        for name, path in skills.items():
            self.assertEqual(path, root / "skills" / name / "SKILL.md")
            self.assertTrue(path.is_file())

    def test_profiles(self):
        for mid in [impl.DEFAULT_MODEL, "drama3-apex-25tight", "fish/S2-Pro-GGUF", "s2pro"]:
            self.assertEqual(impl._model_profile(mid, {}), "fish")
        for mid in ["drama-30", "router", "fish-other", "mydrama3", "tts"]:
            self.assertEqual(impl._model_profile(mid, {}), "basic")
        self.cfg["model_profiles"] = {"alias": "fish", "drama3": "basic"}
        self.assertEqual(impl._model_profile("alias", self.cfg), "fish")
        self.assertEqual(impl._model_profile("drama3", self.cfg), "basic")

    def test_models_api(self):
        response = {"data": [
            {"id": "unknown"}, {"id": "tts", "architecture": {"output_modalities": ["audio"]}},
            {"id": "stt", "architecture": {"input_modalities": ["audio"], "output_modalities": ["text"]}},
            {"id": "drama3"},
        ]}
        with patch.object(common.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(response).encode())) as req:
            result = self.routes["/models"]()
        req.assert_called_once_with("http://localhost:9932/v1/models", timeout=3)
        self.assertEqual([v["audio"] for v in result["models"]], [None, True, False, None])
        self.assertEqual([v["profile"] for v in result["models"]], ["basic"] * 3 + ["fish"])

    def test_basic_real_wav_request_and_stream_guard(self):
        self.cfg.update(n_predict=-1, seed=-1, speaker_ref_audio="missing",
                        extra_body={"speaker_ref_text": "PRIVATE", "temperature": 1, "model": "drama3"})
        out = self.home / "out.wav"
        audio = wav()
        with patch.object(impl, "_resolve_reference", side_effect=AssertionError), patch.object(
                impl.urllib.request, "urlopen", return_value=io.BytesIO(audio)) as req:
            self.provider.synthesize("hello", str(out), voice="old", model="other")
            with self.assertRaises(impl.StreamNotSupported):
                self.provider.stream_pcm("hello", voice="old", model="other")
        req.assert_called_once()
        request = req.call_args.args[0]
        self.assertEqual(request.full_url, "http://localhost:9932/v1/audio/speech")
        self.assertEqual(json.loads(request.data), {"model": "other", "input": "hello", "response_format": "wav"})
        self.assertEqual(out.read_bytes(), audio)

    def test_expressive_cue_text_passes_through_both_synthesis_modes(self):
        text = "[whispering] 這是個秘密。[break] [warm and gentle] Good morning."
        out = self.home / "out.wav"
        with patch.object(self.provider, "_post", return_value=wav()) as post:
            self.provider.synthesize(text, str(out), model="drama3", format="wav")
        self.assertEqual(post.call_args.args[1]["input"], text)
        self.assertEqual(post.call_args.args[1]["response_format"], "wav")
        with patch.object(self.provider, "_post_stream", return_value=(44100, 16, 8820)) as post:
            self.provider.stream_pcm(text, model="drama3")
        self.assertEqual(post.call_args.args[1]["input"], text)
        self.assertEqual(post.call_args.args[1]["response_format"], "pcm")

    def test_preset_is_scoped_to_model(self):
        self.cfg["preset_voices"] = {"tts": "narrator"}
        self.assertEqual(impl._speech_body(self.cfg, "tts", "old")[0]["voice"], "narrator")
        self.assertNotIn("voice", impl._speech_body(self.cfg, "other", "old")[0])

    def test_voice_round_trip(self):
        root = self.home / "voices" / "llamacpp-tts"
        folder = root / "sample-1"
        folder.mkdir(parents=True)
        (folder / "reference.wav").write_bytes(wav())
        (folder / "reference.txt").write_text("hello", encoding="utf-8")
        self.assertFalse(self.provider.list_voices())
        (folder / "voice.json").write_text('{"title":"Sample 1"}', encoding="utf-8")
        self.assertTrue(self.routes["/selected"]({"id": "sample-1"})["ok"])
        path = self.home / "plugin-data" / "llamacpp-tts" / "selected-voice.json"
        self.assertEqual(json.loads(path.read_text()), {"voice_id": "sample-1"})
        self.cfg["model"] = "other"
        self.assertFalse(self.provider.list_voices())
        self.assertNotIn("speaker_ref_b64", impl._speech_body(self.cfg, "other", None)[0])
        self.cfg["model"] = "drama3"
        self.assertEqual(self.provider.list_voices(), [{"id": "sample-1", "display": "Sample 1"}])
        for stream in [True, False]:
            body, _ = impl._speech_body(self.cfg, "drama3", None, stream)
            self.assertEqual(body["speaker_ref_text"], "hello")
            self.assertEqual(base64.b64decode(body["speaker_ref_b64"]), wav())
            self.assertEqual(body["response_format"], "pcm" if stream else "wav")
        self.routes["/selected"]({"id": "none"})
        self.assertNotIn("speaker_ref_text", impl._speech_body(self.cfg, "drama3", None)[0])

    def _make_voice(self, vid, root=None):
        if root is None:
            root = self.home / "voices" / "llamacpp-tts"
        folder = root / vid
        folder.mkdir(parents=True)
        (folder / "voice.json").write_text(json.dumps({"title": vid}), encoding="utf-8")
        (folder / "reference.wav").write_bytes(wav())
        (folder / "reference.txt").write_text("hello", encoding="utf-8")
        return folder

    def test_clone_source_audition_does_not_create_or_select_voice(self):
        self._make_voice("existing")
        self.routes["/selected"]({"id": "existing"})
        before = self.routes["/voices"]()
        audition = self.routes["/clone_sample"]
        result = audition({"audio_b64": base64.b64encode(wav()).decode("ascii")})
        self.assertTrue(result["ok"])
        self.assertEqual(base64.b64decode(result["audio_b64"]), wav())
        self.assertEqual(self.routes["/voices"](), before)
        for payload in ({}, {"audio_b64": "invalid!"}, {"audio_b64": ""}):
            self.assertFalse(audition(payload)["ok"])
        self.assertFalse(audition({"audio_b64": "A" * (12 * 1024 * 1024)})["ok"])

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not available")
    def test_clone_source_mp3_audition_normalizes_to_wav(self):
        mp3 = subprocess.run(["ffmpeg", "-v", "error", "-f", "wav", "-i", "pipe:0",
                              "-codec:a", "libmp3lame", "-f", "mp3", "pipe:1"],
                             input=wav(), capture_output=True, check=True).stdout
        result = self.routes["/clone_sample"]({"audio_b64": base64.b64encode(mp3).decode("ascii")})
        self.assertTrue(result["ok"], result)
        decoded = base64.b64decode(result["audio_b64"])
        with wave.open(io.BytesIO(decoded), "rb") as f:
            self.assertEqual(f.getframerate(), 32000)
            self.assertEqual(f.getnchannels(), 1)
            self.assertGreater(f.getnframes(), 0)
        self.assertFalse(self.routes["/voices"]()["voices"])

    def test_favorite_is_persistent_profile_local_and_independent_of_selection(self):
        self._make_voice("a")
        self._make_voice("b")
        self.assertTrue(self.routes["/selected"]({"id": "a"})["ok"])
        favorite = self.routes["/voice_favorite"]
        self.assertTrue(favorite({"id": "b", "favorite": True})["ok"])
        rows = {v["id"]: v for v in self.routes["/voices"]()["voices"]}
        self.assertTrue(rows["b"]["favorite"])
        self.assertFalse(rows["a"]["favorite"])
        self.assertTrue(rows["a"]["current"])
        self.assertEqual(json.loads(Path(impl._state_file()).read_text()), {"voice_id": "a"})
        self.assertEqual(impl._library_state(), {"favorites": ["b"], "removed": []})
        with patch.object(impl, "_home", return_value=self.home / "another-profile"):
            self.assertEqual(impl._library_state(), {"favorites": [], "removed": []})
        self.assertTrue(favorite({"id": "b", "favorite": False})["ok"])
        self.assertFalse(self.routes["/voices"]()["voices"][1]["favorite"])
        for payload in ({"id": "none", "favorite": True}, {"id": "b", "favorite": "true"},
                        {"id": "../b", "favorite": True}, {"id": "missing", "favorite": True}):
            self.assertFalse(favorite(payload)["ok"])

    def test_remove_settings_only_preserves_files_and_can_restore(self):
        folder = self._make_voice("sample")
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        self.cfg["model"] = "drama3"
        self.routes["/selected"]({"id": "sample"})
        self.routes["/voice_favorite"]({"id": "sample", "favorite": True})
        result = self.routes["/voice_remove"]({"id": "sample", "delete_files": False})
        self.assertTrue(result["ok"])
        self.assertFalse(result["files_deleted"])
        self.assertEqual(self.routes["/voices"]()["voices"], [])
        self.assertEqual(self.routes["/voices"]()["selected"], {"mode": "none"})
        self.assertEqual(json.loads(Path(impl._state_file()).read_text()), {"voice_id": None})
        self.assertEqual(impl._library_state(), {"favorites": [], "removed": ["sample"]})
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)
        self.assertFalse(self.provider.list_voices())
        self.assertFalse(self.routes["/selected"]({"id": "sample"})["ok"])
        self.assertNotIn("speaker_ref_b64", impl._speech_body(self.cfg, "drama3", None)[0])
        # A stale older process writing a removed ID cannot activate that voice.
        common._write_state({"voice_id": "sample"})
        self.assertEqual(common._current_selection(), {"mode": "none"})
        self.assertNotIn("speaker_ref_b64", impl._speech_body(self.cfg, "drama3", None)[0])
        common._write_state({"voice_id": None})
        common._restore_voice("sample")
        self.assertEqual(self.routes["/voices"]()["voices"][0]["id"], "sample")
        self.assertFalse(self.routes["/voices"]()["voices"][0]["favorite"])

    def test_remove_files_only_dedicated_managed_voice(self):
        folder = self._make_voice("sample")
        other = self._make_voice("other")
        self.routes["/selected"]({"id": "other"})
        self.assertTrue(next(v for v in self.routes["/voices"]()["voices"] if v["id"] == "sample")["can_delete_files"])
        result = self.routes["/voice_remove"]({"id": "sample", "delete_files": True})
        self.assertTrue(result["ok"])
        self.assertTrue(result["files_deleted"])
        self.assertFalse(folder.exists())
        self.assertTrue((other / "reference.wav").exists())
        self.assertEqual(common._current_selection()["id"], "other")
        for payload in ({"id": "none", "delete_files": True}, {"id": "../other", "delete_files": True},
                        {"id": "other", "delete_files": 1}, {"id": "other"}):
            self.assertFalse(self.routes["/voice_remove"](payload)["ok"])
        self.assertTrue(other.is_dir())

    def test_remove_protects_external_extra_linked_and_config_reference_files(self):
        managed = self._make_voice("managed")
        external_root = self.home / "external"
        external = self._make_voice("external", external_root)
        self.cfg["voice_roots"] = [str(managed.parent), str(external_root)]
        def rows():
            return {v["id"]: v for v in self.routes["/voices"]()["voices"]}
        remove = self.routes["/voice_remove"]
        self.assertFalse(rows()["external"]["can_delete_files"])
        self.assertFalse(remove({"id": "external", "delete_files": True})["ok"])
        self.assertTrue((external / "reference.wav").exists())
        extra = managed / "personal-notes.txt"
        extra.write_text("keep")
        self.assertFalse(rows()["managed"]["can_delete_files"])
        self.assertFalse(remove({"id": "managed", "delete_files": True})["ok"])
        self.assertEqual(extra.read_text(), "keep")
        extra.unlink()
        self.cfg["speaker_ref_audio"] = str(managed / "reference.wav")
        self.assertFalse(rows()["managed"]["can_delete_files"])
        self.assertFalse(remove({"id": "managed", "delete_files": True})["ok"])
        del self.cfg["speaker_ref_audio"]
        shared = self.home / "shared.wav"
        os.link(managed / "reference.wav", shared)
        self.assertFalse(rows()["managed"]["can_delete_files"])
        self.assertFalse(remove({"id": "managed", "delete_files": True})["ok"])
        self.assertEqual(shared.read_bytes(), wav())
        shared.unlink()
        self.assertTrue(rows()["managed"]["can_delete_files"])
        self.assertTrue(remove({"id": "external", "delete_files": False})["ok"])
        self.assertTrue((external / "reference.wav").exists())

    def test_remove_protects_symlinked_voice_folder(self):
        external = self._make_voice("sample", self.home / "external")
        root = self.home / "voices" / "llamacpp-tts"
        root.mkdir(parents=True)
        try:
            (root / "sample").symlink_to(external, target_is_directory=True)
        except OSError:
            self.skipTest("Directory symlinks unavailable")
        self.assertFalse(self.routes["/voices"]()["voices"][0]["can_delete_files"])
        self.assertFalse(self.routes["/voice_remove"]({"id": "sample", "delete_files": True})["ok"])
        self.assertTrue((external / "reference.wav").exists())

    def test_remove_protects_files_shared_by_another_voice(self):
        managed = self._make_voice("managed")
        other = self._make_voice("other")
        (other / "reference.wav").unlink()
        try:
            (other / "reference.wav").symlink_to(managed / "reference.wav")
        except OSError:
            self.skipTest("File symlinks unavailable")
        rows = {v["id"]: v for v in self.routes["/voices"]()["voices"]}
        self.assertFalse(rows["managed"]["can_delete_files"])
        self.assertFalse(self.routes["/voice_remove"]({"id": "managed", "delete_files": True})["ok"])
        self.assertTrue((managed / "reference.wav").exists())
        # Removing the other voice from the profile does not authorize deleting shared files.
        self.assertTrue(self.routes["/voice_remove"]({"id": "other", "delete_files": False})["ok"])
        self.assertFalse(self.routes["/voice_remove"]({"id": "managed", "delete_files": True})["ok"])

    def test_failed_library_write_preserves_voice_files(self):
        folder = self._make_voice("sample")
        with patch.object(common, "_write_library", side_effect=OSError("disk")):
            result = self.routes["/voice_remove"]({"id": "sample", "delete_files": True})
        self.assertFalse(result["ok"])
        self.assertTrue((folder / "reference.wav").exists())
        self.assertEqual(len(self.routes["/voices"]()["voices"]), 1)

    def test_node_cache_and_disconnect(self):
        base = "http://localhost:9932"
        response = {"data": [{"id": "drama3"}, {"id": "other"}]}
        with patch.object(common.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(response).encode())):
            self.assertTrue(common._probe_router(base + "/v1/", "other")["online"])
        with patch.object(common.urllib.request, "urlopen", side_effect=OSError):
            for port in [9930, 9931]:
                unknown = common._probe_router(f"http://localhost:{port}", "drama3")
                self.assertFalse(unknown["online"] or unknown["cached"] or unknown["models"])
            known = self.routes["/models"](base)
            self.assertTrue(known["cached"])
            self.assertEqual(known["preferred"], "other")
            self.assertEqual([m["id"] for m in known["models"]], ["drama3", "other"])
        with patch.object(common.urllib.request, "urlopen", return_value=io.BytesIO(b'{"data":[]}')):
            self.assertEqual(common._probe_router(base, "drama3")["models"], [])
        with patch.object(common.urllib.request, "urlopen", side_effect=OSError):
            self.assertFalse(common._probe_router(base)["cached"])

    def test_installer(self):
        from install import install
        dest = install(self.home)
        self.assertTrue((dest / "dashboard/plugin_api.py").is_file())
        self.assertTrue((dest / "skills/voice/SKILL.md").is_file())
        self.assertTrue((dest / "skills/expressive-speech/SKILL.md").is_file())
        self.assertFalse((self.home / "skills").exists())
        self.assertFalse((dest / "tests").exists())
        state = Path(impl._state_file())
        state.parent.mkdir(parents=True)
        state.write_text("preserved")
        install(self.home)
        self.assertEqual(state.read_text(), "preserved")

    def test_installer_reports_partial_update(self):
        from install import FILES, check, install
        dest = install(self.home)
        self.assertFalse(check(self.home))
        self.assertIn("dashboard/tts_agent.py", FILES)
        (dest / "dashboard/tts_agent.py").unlink()
        (dest / "skills/expressive-speech/SKILL.md").unlink()
        (dest / "__init__.py").write_text("# old release")
        self.assertEqual(check(self.home), [
            "Installed file differs: __init__.py",
            "Missing installed file: skills/expressive-speech/SKILL.md",
            "Missing installed file: dashboard/tts_agent.py",
        ])
        install(self.home)
        self.assertFalse(check(self.home))

    def test_installer_rejects_incomplete_source(self):
        from install import SOURCE, install
        with patch("install.SOURCE", self.home):
            with self.assertRaisesRegex(FileNotFoundError, "dashboard/tts_agent.py"):
                install(self.home)
        self.assertFalse((self.home / "plugins").exists())
