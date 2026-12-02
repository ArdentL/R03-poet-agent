"""Punctuation-aware PCM edits using service-provided word timestamps."""

from __future__ import annotations

import io
import struct
import unittest
import wave
from copy import deepcopy

import _paths  # noqa: F401

from audio.pauses import cap_punctuation_pauses
from contracts import IntegrationError

RATE = 24000


def wav(pcm: bytes) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as result:
        result.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        result.writeframes(pcm)
    return output.getvalue()


def frames(audio: bytes) -> bytes:
    with wave.open(io.BytesIO(audio), "rb") as source:
        return source.readframes(source.getnframes())


def token(text: str, start: int, end: int) -> dict:
    return {"text": text, "start_time": start, "end_time": end}


class PauseTests(unittest.TestCase):
    def test_all_punctuation_caps_preserve_speech_intro_and_outro_exactly(self) -> None:
        for punctuation, keep_ms in (
            ("，", 400),
            ("、", 400),
            ("。", 800),
            ("？", 800),
            ("！", 800),
            (",", 400),
            (".", 800),
            ("?", 800),
            ("!", 800),
        ):
            with self.subTest(punctuation=punctuation):
                # The gap contains background audio, rather than digital silence.
                intro = struct.pack("<h", 50) * 2400
                first = struct.pack("<h", 1000) * 12000
                gap = struct.pack("<h", 100) * 36000
                second = struct.pack("<h", -2000) * 12000
                outro = struct.pack("<h", 60) * 4800
                subtitle = {
                    "sentences": [
                        {
                            "words": [
                                token("春眠", 100, 600),
                                token("不觉晓", 2100, 2600),
                            ]
                        }
                    ]
                }
                result = cap_punctuation_pauses(
                    wav(intro + first + gap + second + outro),
                    "春眠" + punctuation + "不觉晓。",
                    subtitle,
                )
                self.assertEqual(
                    frames(result),
                    intro + first + gap[: keep_ms * RATE // 1000 * 2] + second + outro,
                )

    def test_missing_mismatched_or_unsafe_timestamps_fail_instead_of_guessing(self) -> None:
        audio = wav(b"\0\0" * 72000)
        valid = {"sentences": [{"words": [token("甲", 0, 500), token("乙", 2500, 3000)]}]}
        cases = [
            None,
            {},
            {"sentences": []},
            {"sentences": [None]},
            {"sentences": [{"words": [token("甲乙", 0, 3000)]}]},
        ]
        for field, value in (
            ("start_time", -1),
            ("start_time", True),
            ("start_time", 499),
            ("end_time", 3001),
            ("end_time", "3000"),
            ("text", "丙"),
        ):
            subtitle = deepcopy(valid)
            subtitle["sentences"][0]["words"][1][field] = value
            cases.append(subtitle)
        for subtitle in cases:
            with self.subTest(subtitle=subtitle), self.assertRaises(IntegrationError):
                cap_punctuation_pauses(audio, "甲，乙。", subtitle)


if __name__ == "__main__":
    unittest.main()
