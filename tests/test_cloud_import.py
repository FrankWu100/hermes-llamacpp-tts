"""Regression tests for public Fish Audio imports (no network or Hermes needed)."""

from datetime import datetime, timezone
import io
import base64
import wave
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from dashboard import tts_cloud, tts_common


VOICE_ID = "a" * 32
MODEL_URL = f"https://api.fish.audio/model/{VOICE_ID}"
SAMPLE_URL = "https://example.invalid/sample.mp3?signature=temporary-test-value"
SAMPLE_AUDIO = b"ID3" + b"test audio"


class Router:
    def __init__(self):
        self.routes = {}

    def _register(self, method, path):
        def decorator(handler):
            self.routes[method, path] = handler
            return handler
        return decorator

    def get(self, path):
        return self._register("GET", path)

    def post(self, path):
        return self._register("POST", path)


class PublicCloudImportTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        for mock in (patch.object(tts_common._impl(), "_home", return_value=self.root),
                     patch.object(tts_common, "_llamacpp_cfg", return_value={"clone_root": str(self.root / "voices")})):
            mock.start()
            self.addCleanup(mock.stop)
        self.home = self.root
        self.root = self.root / "voices"
        self.root.mkdir()
        router = Router()
        tts_cloud.setup(router, tts_common)
        self.lookup = router.routes["GET", "/cloud_model"]
        self.preview_sample = router.routes["GET", "/cloud_sample"]
        self.import_voice = router.routes["POST", "/cloud_import"]
        self.voice = {
            "_id": VOICE_ID,
            "type": "tts",
            "title": "測試聲音",
            "visibility": "public",
            "dmca_taken_down": False,
            "source": "web_preflight",
            "licensed": True,
            "samples": [{"title": "Preview", "text": "你好", "audio": SAMPLE_URL}],
        }
        self.urls = []
        # Even a previously configured Fish API key must not be sent.
        env = patch.dict(os.environ, {"FISH_API_KEY": "unused-test-token"})
        env.start()
        self.addCleanup(env.stop)

    def respond(self, request, timeout):
        self.assertIsNone(request.get_header("Authorization"))
        url = request.full_url
        self.urls.append(url)
        if url == MODEL_URL:
            return io.BytesIO(json.dumps(self.voice, ensure_ascii=False).encode("utf-8"))
        if url == SAMPLE_URL:
            return io.BytesIO(SAMPLE_AUDIO)
        self.fail(f"Unexpected request: {url}")

    def test_anonymous_lookup_decodes_utf8_and_hides_signed_url(self):
        with patch.object(tts_cloud.urllib.request, "urlopen", side_effect=self.respond):
            result = self.lookup(VOICE_ID)
        self.assertTrue(result["ok"])
        self.assertEqual(result["voice"]["title"], "測試聲音")
        self.assertTrue(result["voice"]["samples"][0]["audio_available"])
        self.assertNotIn("signature", json.dumps(result))
        self.assertEqual(self.urls, [MODEL_URL])

    def test_audition_public_importable_sample_without_saving_or_exposing_url(self):
        audio = io.BytesIO()
        with wave.open(audio, "wb") as f:
            f.setparams((1, 2, 24000, 0, "NONE", ""))
            f.writeframes(bytes(2400))
        wav_url = "https://example.invalid/preview.wav?signature=temporary-test-value"
        self.voice["samples"] = [
            {"title": "No transcript", "text": "", "audio": SAMPLE_URL},
            {"title": "Importable", "text": "Hello", "audio": wav_url}
        ]
        def respond(req, timeout):
            if req.full_url == wav_url:
                self.urls.append(req.full_url)
                return io.BytesIO(audio.getvalue())
            return self.respond(req, timeout)
        with patch.object(tts_cloud.urllib.request, "urlopen", side_effect=respond):
            result = self.preview_sample(VOICE_ID)
        self.assertTrue(result["ok"])
        self.assertEqual(result["mime"], "audio/wav")
        self.assertEqual(base64.b64decode(result["audio_b64"]), audio.getvalue())
        self.assertEqual(self.urls, [MODEL_URL, wav_url])
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertNotIn("signature", json.dumps(result))

    def test_audition_rechecks_public_access_and_rejects_bad_id(self):
        self.voice["visibility"] = "private"
        with patch.object(tts_cloud.urllib.request, "urlopen", side_effect=self.respond):
            self.assertEqual(self.preview_sample("invalid")["kind"], "validation")
            self.assertEqual(self.preview_sample(VOICE_ID)["kind"], "access")
        self.assertEqual(self.urls, [MODEL_URL])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_anonymous_import_saves_audio_transcript_and_safe_metadata(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(tts_cloud.urllib.request, "urlopen", side_effect=self.respond):
                result = self.import_voice({"id": VOICE_ID, "rights_acknowledged": True})
        self.assertTrue(result["ok"])
        self.assertEqual(self.urls, [MODEL_URL, SAMPLE_URL])
        folder = self.root / VOICE_ID
        self.assertEqual((folder / "reference.mp3").read_bytes(), SAMPLE_AUDIO)
        self.assertEqual((folder / "reference.txt").read_text(encoding="utf-8-sig"), "你好")
        metadata = json.loads((folder / "voice.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(metadata["title"], "測試聲音")
        self.assertEqual(metadata["source"]["type"], "fish.audio")
        self.assertIs(metadata["source"]["licensed"], True)
        self.assertEqual({p.name for p in folder.iterdir()}, {"voice.json", "reference.mp3", "reference.txt"})
        self.assertEqual(metadata["license"], "unknown")
        self.assertIs(metadata["rights_acknowledged"], True)
        imported_at = datetime.fromisoformat(metadata["imported_at"])
        self.assertEqual(imported_at.utcoffset(), timezone.utc.utcoffset(None))
        self.assertLess(abs((datetime.now(timezone.utc) - imported_at).total_seconds()), 60)
        self.assertNotIn("signature", json.dumps(metadata))

    def test_import_requires_explicit_boolean_acknowledgement_before_network_or_disk(self):
        with patch.object(tts_cloud.urllib.request, "urlopen") as opener:
            for extra in ({}, {"rights_acknowledged": False}, {"rights_acknowledged": None},
                          {"rights_acknowledged": "true"}, {"rights_acknowledged": 1}):
                with self.subTest(extra=extra):
                    result = self.import_voice({"id": VOICE_ID, **extra})
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["kind"], "rights")
            opener.assert_not_called()
        self.assertFalse((self.root / VOICE_ID).exists())

    def test_existing_voice_is_not_overwritten_and_removed_voice_restores(self):
        folder = self.root / VOICE_ID
        folder.mkdir()
        (folder / "reference.mp3").write_bytes(b"ID3 original")
        (folder / "reference.txt").write_text("Original transcript", encoding="utf-8")
        (folder / "voice.json").write_text('{"title":"Original","custom_name":"Custom"}', encoding="utf-8")
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        self.assertTrue(tts_common._remove_voice({"id": VOICE_ID, "delete_files": False})["ok"])
        self.assertEqual(tts_common._scan_voices(), [])
        with patch.object(tts_cloud.urllib.request, "urlopen", side_effect=self.respond):
            result = self.import_voice({"id": VOICE_ID, "rights_acknowledged": True})
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["already_exists"])
        self.assertTrue(result["voice"]["selectable"])
        self.assertEqual(result["voice"]["title"], "Custom")
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)
        self.assertEqual(self.urls, [MODEL_URL])
        self.assertEqual(tts_common._scan_voices()[0]["id"], VOICE_ID)
        self.assertEqual(tts_common._current_selection(), {"mode": "none"})

    def test_legacy_folder_recovers_missing_metadata_without_downloading(self):
        folder = self.root / VOICE_ID
        folder.mkdir()
        (folder / "reference.mp3").write_bytes(b"ID3 existing")
        (folder / "reference.txt").write_text("舊文字", encoding="utf-8")
        (folder / "model.json").write_text('{"legacy":true}', encoding="utf-8")
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        self.assertFalse(tts_common._scan_voices())
        self.voice["samples"] = []
        with patch.object(tts_cloud.urllib.request, "urlopen", side_effect=self.respond):
            self.assertTrue(self.lookup(VOICE_ID)["voice"]["local_reference_available"])
            result = self.import_voice({"id": VOICE_ID, "rights_acknowledged": True})
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["repaired"])
        self.assertTrue(result["voice"]["selectable"])
        self.assertEqual(self.urls, [MODEL_URL, MODEL_URL])
        self.assertEqual({name: (folder / name).read_bytes() for name in before}, before)
        self.assertEqual(tts_common._scan_voices()[0]["title"], "測試聲音")

    def test_incomplete_existing_folder_downloads_matching_pair_and_preserves_old_files(self):
        folder = self.root / VOICE_ID
        folder.mkdir()
        (folder / "reference.mp3").write_bytes(b"ID3 old")
        (folder / "voice.json").write_text('{"title":"Original","custom_name":"My voice"}', encoding="utf-8")
        (folder / "notes.txt").write_text("keep", encoding="utf-8")
        with patch.object(tts_cloud.urllib.request, "urlopen", side_effect=self.respond):
            result = self.import_voice({"id": VOICE_ID, "rights_acknowledged": True, "select": True})
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["repaired"])
        self.assertTrue(result["voice"]["selectable"])
        self.assertEqual(self.urls, [MODEL_URL, SAMPLE_URL])
        self.assertEqual((folder / "reference.mp3").read_bytes(), SAMPLE_AUDIO)
        self.assertEqual((folder / "reference.txt").read_text(encoding="utf-8"), "你好")
        self.assertEqual(next(folder.glob(".fish-import-backup-*")).joinpath("reference.mp3").read_bytes(), b"ID3 old")
        self.assertEqual((folder / "notes.txt").read_text(), "keep")
        self.assertEqual(tts_common._current_selection()["title"], "My voice")

    def test_empty_existing_folder_downloads_and_imports(self):
        (self.root / VOICE_ID).mkdir()
        with patch.object(tts_cloud.urllib.request, "urlopen", side_effect=self.respond):
            result = self.import_voice({"id": VOICE_ID, "rights_acknowledged": True})
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["repaired"])
        self.assertEqual(self.urls, [MODEL_URL, SAMPLE_URL])
        self.assertEqual(tts_common._scan_voices()[0]["id"], VOICE_ID)

    def test_failed_repair_leaves_existing_files_untouched(self):
        folder = self.root / VOICE_ID
        folder.mkdir()
        old = folder / "reference.mp3"
        old.write_bytes(b"ID3 old")
        with patch.object(tts_cloud.urllib.request, "urlopen",
                          side_effect=[io.BytesIO(json.dumps(self.voice).encode()), io.BytesIO(b"invalid")]):
            result = self.import_voice({"id": VOICE_ID, "rights_acknowledged": True})
        self.assertFalse(result["ok"])
        self.assertEqual(result["kind"], "download")
        self.assertEqual(list(folder.iterdir()), [old])
        self.assertEqual(old.read_bytes(), b"ID3 old")

    def test_failed_publish_restores_original_files(self):
        folder = self.root / VOICE_ID
        folder.mkdir()
        old = folder / "reference.mp3"
        old.write_bytes(b"ID3 old")
        rename = Path.rename
        def fail_once(path, target):
            if path.name == "reference.txt" and path.parent.name == "voice":
                raise OSError("simulated write failure")
            return rename(path, target)
        with patch.object(tts_cloud.urllib.request, "urlopen", side_effect=self.respond), patch.object(Path, "rename", fail_once):
            result = self.import_voice({"id": VOICE_ID, "rights_acknowledged": True})
        self.assertFalse(result["ok"], result)
        self.assertEqual(list(folder.iterdir()), [old])
        self.assertEqual(old.read_bytes(), b"ID3 old")

    def test_repair_protects_linked_file(self):
        folder = self.root / VOICE_ID
        folder.mkdir()
        original = self.home / "original.mp3"
        original.write_bytes(b"ID3 original")
        try:
            (folder / "reference.mp3").symlink_to(original)
        except OSError:
            self.skipTest("Symlinks unavailable")
        with patch.object(tts_cloud.urllib.request, "urlopen", side_effect=self.respond):
            result = self.import_voice({"id": VOICE_ID, "rights_acknowledged": True})
        self.assertFalse(result["ok"])
        self.assertTrue((folder / "reference.mp3").is_symlink())
        self.assertEqual(original.read_bytes(), b"ID3 original")

    def test_nonpublic_voice_is_not_lookupable_or_imported(self):
        self.voice["visibility"] = "private"
        with patch.object(tts_cloud.urllib.request, "urlopen", side_effect=self.respond):
            self.assertEqual(self.lookup(VOICE_ID)["kind"], "access")
            self.assertEqual(self.import_voice({"id": VOICE_ID, "rights_acknowledged": True})["kind"], "access")
        self.assertEqual(self.urls, [MODEL_URL, MODEL_URL])
        self.assertFalse((self.root / VOICE_ID).exists())

    def test_takedown_voice_is_not_imported(self):
        self.voice["dmca_taken_down"] = True
        with patch.object(tts_cloud.urllib.request, "urlopen", side_effect=self.respond):
            self.assertEqual(self.lookup(VOICE_ID)["kind"], "takedown")
            self.assertEqual(self.import_voice({"id": VOICE_ID, "rights_acknowledged": True})["kind"], "takedown")
        self.assertFalse((self.root / VOICE_ID).exists())

    def test_unauthorized_and_forbidden_do_not_request_api_key(self):
        for code in (401, 403):
            with self.subTest(code=code):
                error = urllib.error.HTTPError(MODEL_URL, code, "Denied", {}, None)
                with patch.object(tts_cloud.urllib.request, "urlopen", side_effect=error):
                    for result in (self.lookup(VOICE_ID), self.import_voice({"id": VOICE_ID, "rights_acknowledged": True})):
                        self.assertFalse(result["ok"])
                        self.assertEqual(result["kind"], "access")
                        self.assertNotIn("key", result["message"].lower())

    def test_invalid_id_never_calls_network(self):
        with patch.object(tts_cloud.urllib.request, "urlopen") as opener:
            self.assertEqual(self.lookup("invalid")["kind"], "validation")
            self.assertEqual(self.import_voice({"id": "invalid"})["kind"], "validation")
        opener.assert_not_called()

    def test_invalid_audio_does_not_leave_new_voice_folder(self):
        with patch.object(
            tts_cloud.urllib.request, "urlopen",
            side_effect=[io.BytesIO(json.dumps(self.voice).encode()), io.BytesIO(b"not audio")],
        ):
            result = self.import_voice({"id": VOICE_ID, "rights_acknowledged": True})
        self.assertEqual(result["kind"], "download")
        self.assertFalse((self.root / VOICE_ID).exists())


if __name__ == "__main__":
    unittest.main()
