"""Speech generation with pause capping and actionable upstream errors."""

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
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {}, clear=True).start()
        self.log = root / "llm.log"
        patch.object(speech, "DIALOGUE_LOG", self.log).start()

    def configure(self, text: str) -> None:
        (self.app / ".env").write_text(text, encoding="utf-8")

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

    def test_subtitle_enabled_generation_returns_pause_capped_audio(self) -> None:
        first = struct.pack("<h", 1500) * 12000
        second = struct.pack("<h", -1500) * 12000
        audio = wav_fixture(first + b"\0\0" * 36000 + second)
        response = io.BytesIO(
            json.dumps(
                {
                    "audio": base64.b64encode(audio).decode("ascii"),
                    "subtitle": {
                        "sentences": [
                            {
                                "words": [
                                    {"text": "春眠", "start_time": 0, "end_time": 500},
                                    {"text": "不觉晓", "start_time": 2000, "end_time": 2500},
                                ]
                            }
                        ]
                    },
                }
            ).encode()
        )
        with patch.object(speech, "build_opener") as opener:
            opener.return_value.open.return_value = response
            result = speech.synthesize(
                "语气：轻柔。\n春眠，不觉晓。", "test-key", spoken_text="春眠，不觉晓。"
            )
            payload = json.loads(opener.return_value.open.call_args.args[0].data)
        self.assertTrue(payload["audio_config"]["enable_subtitle"])
        with wave.open(io.BytesIO(result), "rb") as output:
            self.assertEqual(output.getnframes(), 33600)
            self.assertEqual(
                output.readframes(output.getnframes()), first + b"\0\0" * 9600 + second
            )


if __name__ == "__main__":
    unittest.main()
