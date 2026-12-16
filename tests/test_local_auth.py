"""The optional local synthesis token must not be required."""

import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "drama3_local_test", Path(__file__).resolve().parents[1] / "__init__.py"
)
provider_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provider_module)


class OptionalLocalAuthTests(unittest.TestCase):
    def test_wav_and_stream_auth_is_optional(self):
        provider = provider_module.Drama3LocalTTSProvider()
        url = "http://127.0.0.1:9932/v1/audio/speech"
        for key in ("", "test-token"):
            with self.subTest(key_present=bool(key)):
                expected = f"Bearer {key}" if key else None
                with patch.object(provider_module.urllib.request, "urlopen",
                                  return_value=io.BytesIO(b"wav")) as opener:
                    self.assertEqual(provider._post(url, {}, key, 10), b"wav")
                    self.assertEqual(opener.call_args.args[0].get_header("Authorization"), expected)
                response = io.BytesIO(b"pcm")
                response.headers = {"Content-Type": "audio/pcm; rate=44100; bits=16"}
                with patch.object(provider_module.urllib.request, "urlopen",
                                  return_value=response) as opener:
                    chunks = []
                    self.assertEqual(provider._post_stream(url, {}, key, 10, chunks.append),
                                     (44100, 16, 3))
                    self.assertEqual(chunks, [b"pcm"])
                    self.assertEqual(opener.call_args.args[0].get_header("Authorization"), expected)


if __name__ == "__main__":
    unittest.main()
