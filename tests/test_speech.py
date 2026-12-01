"""Speech credential compatibility and upstream error regressions."""

import base64
import io
import json
import os
import struct
import tempfile
import unittest
import wave
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import _paths  # noqa: F401

from app import settings
from audio import speech
from contracts import IntegrationError


def wav_fixture(frames: bytes, *, channels: int = 1, width: int = 2, rate: int = 24000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(width)
        output.setframerate(rate)
        output.writeframes(frames)
    return buffer.getvalue()


class SpeechTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.app = root / "app"
        self.app.mkdir()
        (root / "sdk").mkdir()
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {}, clear=True).start()

    def configure(self, text: str) -> None:
        (self.app / ".env").write_text(text, encoding="utf-8")

    def test_legacy_audio_key_is_loaded(self) -> None:
        self.configure("DOUBAO_AUDIO_API_KEY=legacy-speech-key\n")
        self.assertEqual(settings.configured_key(self.app), "legacy-speech-key")

    def test_speech_key_has_priority_over_alias_and_ark(self) -> None:
        self.configure(
            "DOUBAO_SPEECH_API_KEY=current-speech-key\n"
            "DOUBAO_AUDIO_API_KEY=legacy-speech-key\n"
            "ARK_API_KEY=ark-key\n"
        )
        self.assertEqual(settings.configured_key(self.app), "current-speech-key")

    def test_environment_alias_has_priority_over_ark(self) -> None:
        os.environ["DOUBAO_AUDIO_API_KEY"] = "environment-speech-key"
        self.configure("ARK_API_KEY=ark-key\n")
        self.assertEqual(settings.configured_key(self.app), "environment-speech-key")

    def test_explicit_env_file_and_utf8_bom_are_supported(self) -> None:
        config = Path(self.folder.name) / "audio.env"
        config.write_text(
            'export DOUBAO_SPEECH_API_KEY="explicit-speech-key"\n',
            encoding="utf-8-sig",
        )
        os.environ["POET_AUDIO_ENV_FILE"] = str(config)
        self.configure("DOUBAO_SPEECH_API_KEY=local-speech-key\n")
        self.assertEqual(settings.configured_key(self.app), "explicit-speech-key")

    def test_existing_sibling_sdk_config_is_supported(self) -> None:
        (self.app.parent / "sdk" / ".env").write_text(
            "DOUBAO_SPEECH_API_KEY=sibling-speech-key\n",
            encoding="utf-8",
        )
        self.assertEqual(settings.configured_key(self.app), "sibling-speech-key")

    def test_existing_ark_fallback_is_preserved(self) -> None:
        self.configure("ARK_API_KEY=historical-key\n")
        self.assertEqual(settings.configured_key(self.app), "historical-key")

    def upstream_error(self, status: int, body: bytes) -> str:
        self.configure("DOUBAO_SPEECH_API_KEY=test-key\n")
        headers = Message()
        headers["X-Tt-Logid"] = "test-log-123"
        error = HTTPError(
            speech.ENDPOINT,
            status,
            "upstream error",
            headers,
            io.BytesIO(body),
        )
        with patch.object(speech, "build_opener") as opener:
            opener.return_value.open.side_effect = error
            with self.assertRaises(IntegrationError) as failure:
                speech.synthesize("春眠不觉晓。", settings.configured_key(self.app))
        return str(failure.exception)

    def test_resource_permission_failure_is_identified(self) -> None:
        message = self.upstream_error(
            403,
            b'{"code":45000030,"message":"[resource_id=volc.service_type.10074] requested resource not granted"}',
        )
        self.assertIn("45000030", message)
        self.assertIn("开通管理", message)
        self.assertIn("test-log-123", message)
        self.assertNotIn("鉴权失败", message)

    def test_invalid_key_is_identified(self) -> None:
        message = self.upstream_error(401, b'{"code":45000010,"message":"Invalid X-Api-Key"}')
        self.assertIn("DOUBAO_SPEECH_API_KEY", message)
        self.assertIn("45000010", message)
        self.assertIn("401", message)

    def test_non_json_forbidden_response_stays_actionable(self) -> None:
        message = self.upstream_error(403, b"<html>Forbidden</html>")
        self.assertIn("403", message)
        self.assertIn("权限", message)
        self.assertNotIn("<html>", message)

    def test_generation_uses_speech_protocol_and_decodes_audio(self) -> None:
        self.configure("DOUBAO_SPEECH_API_KEY=test-key\n")
        audio = wav_fixture(struct.pack("<hhh", -1200, 0, 1200))
        response = io.BytesIO(
            json.dumps(
                {
                    "audio": base64.b64encode(audio).decode("ascii"),
                    "duration": 1.0,
                    "original_duration": 1.0,
                    "url": "https://example.invalid/sample.wav",
                }
            ).encode("utf-8")
        )
        with patch.object(speech, "build_opener") as opener:
            opener.return_value.open.return_value = response
            result = speech.synthesize("春眠不觉晓。", settings.configured_key(self.app))
            request = opener.return_value.open.call_args.args[0]
        self.assertEqual(result, audio)
        self.assertEqual(request.full_url, "https://openspeech.bytedance.com/api/v3/tts/create")
        self.assertEqual(request.get_header("X-api-key"), "test-key")
        self.assertEqual(
            json.loads(request.data),
            {
                "model": "seed-audio-1.0",
                "text_prompt": speech.REFERENCE_INSTRUCTION + "春眠不觉晓。",
                "references": [
                    {
                        "audio_data": base64.b64encode(
                            (Path(speech.__file__).parent / speech.REFERENCE_AUDIO).read_bytes()
                        ).decode("ascii")
                    }
                ],
                "audio_config": {"format": "wav", "sample_rate": 24000},
            },
        )

    def test_default_reference_is_valid_wav_within_service_limits(self) -> None:
        audio = (Path(speech.__file__).parent / speech.REFERENCE_AUDIO).read_bytes()
        self.assertLessEqual(len(audio), 10 * 1024 * 1024)
        with wave.open(io.BytesIO(audio), "rb") as reference:
            self.assertEqual(reference.getparams()[:3], (1, 2, 24000))
            self.assertGreater(reference.getnframes(), 0)
            self.assertLessEqual(reference.getnframes() / reference.getframerate(), 30)
            self.assertEqual(
                len(reference.readframes(reference.getnframes())), reference.getnframes() * 2
            )
        self.assertIn("@音频1", speech.REFERENCE_INSTRUCTION)

    def test_reference_audio_is_loaded_independently_of_working_directory(self) -> None:
        previous = Path.cwd()
        try:
            os.chdir(self.folder.name)
            audio = wav_fixture(struct.pack("<h", 1200))
            self.assertEqual(self.synthesize_response(audio), audio)
        finally:
            os.chdir(previous)

    def test_missing_default_reference_stops_before_network_request(self) -> None:
        with (
            patch.object(speech, "files") as resources,
            patch.object(speech, "build_opener") as opener,
        ):
            resources.return_value.joinpath.return_value.read_bytes.side_effect = FileNotFoundError
            with self.assertRaisesRegex(IntegrationError, "默认参考音频"):
                speech.synthesize("春眠不觉晓。", "test-key")
            opener.assert_not_called()

    def test_prompt_limit_includes_reference_instruction(self) -> None:
        maximum = speech.PROMPT_LIMIT - len(speech.REFERENCE_INSTRUCTION)
        audio = wav_fixture(struct.pack("<h", 1200))
        response = io.BytesIO(json.dumps({"audio": base64.b64encode(audio).decode()}).encode())
        with patch.object(speech, "build_opener") as opener:
            opener.return_value.open.return_value = response
            self.assertEqual(speech.synthesize("诗" * maximum, "test-key"), audio)
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(len(json.loads(request.data)["text_prompt"]), speech.PROMPT_LIMIT)
            opener.reset_mock()
            for prompt in ("诗" * (maximum + 1), "", "   "):
                with self.subTest(length=len(prompt)), self.assertRaisesRegex(ValueError, "3000"):
                    speech.synthesize(prompt, "test-key")
            opener.assert_not_called()

    def synthesize_response(self, audio: bytes) -> bytes:
        self.configure("DOUBAO_SPEECH_API_KEY=test-key\n")
        response = io.BytesIO(
            json.dumps(
                {
                    "audio": base64.b64encode(audio).decode("ascii"),
                }
            ).encode("utf-8")
        )
        with patch.object(speech, "build_opener") as opener:
            opener.return_value.open.return_value = response
            return speech.synthesize("春眠不觉晓。", settings.configured_key(self.app))

    def test_stereo_wav_is_mixed_to_mono_for_robot(self) -> None:
        audio = wav_fixture(
            struct.pack("<hhhhhh", 1000, 3000, -3000, -1000, 32767, -32768), channels=2
        )
        result = self.synthesize_response(audio)
        with wave.open(io.BytesIO(result), "rb") as output:
            self.assertEqual(output.getparams()[:4], (1, 2, 24000, 3))
            self.assertEqual(output.readframes(3), struct.pack("<hhh", 2000, -2000, -1))

    def test_mp3_response_is_rejected(self) -> None:
        with self.assertRaisesRegex(IntegrationError, "WAV"):
            self.synthesize_response(b"ID3test-audio")

    def test_8_bit_wav_is_rejected(self) -> None:
        with self.assertRaisesRegex(IntegrationError, "WAV"):
            self.synthesize_response(wav_fixture(b"\x80\x81", width=1))

    def test_unexpected_sample_rate_is_rejected(self) -> None:
        with self.assertRaisesRegex(IntegrationError, "WAV"):
            self.synthesize_response(wav_fixture(b"\x00\x00", rate=44100))

    def test_truncated_wav_is_rejected(self) -> None:
        audio = wav_fixture(struct.pack("<hhh", -1200, 0, 1200))
        with self.assertRaisesRegex(IntegrationError, "WAV"):
            self.synthesize_response(audio[:-2])

    def test_empty_wav_is_rejected(self) -> None:
        with self.assertRaisesRegex(IntegrationError, "WAV"):
            self.synthesize_response(wav_fixture(b""))


if __name__ == "__main__":
    unittest.main()
