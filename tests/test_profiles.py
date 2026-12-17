import base64
import importlib.util
import sys
import io
import json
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
