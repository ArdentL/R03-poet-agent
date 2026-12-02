"""Cap punctuation pauses using synthesis timestamps, without guessing text alignment."""

from __future__ import annotations

import io
import unicodedata
import wave
from typing import Any

from contracts import IntegrationError

PAUSE_MS = {
    "，": 400,
    ",": 400,
    "、": 400,
    "。": 800,
    ".": 800,
    "？": 800,
    "?": 800,
    "！": 800,
    "!": 800,
}


def spoken_characters(text: str) -> str:
    return "".join(
        c for c in text if not c.isspace() and not unicodedata.category(c).startswith("P")
    )


def cap_punctuation_pauses(audio: bytes, text: str, subtitle: Any) -> bytes:
    """Remove the middle of excessive inter-phrase gaps; preserve intro/outro and speech."""
    limits: dict[int, int] = {}
    position = 0
    for char in text:
        if char in PAUSE_MS and position:
            limits[position] = max(limits.get(position, 0), PAUSE_MS[char])
        position += len(spoken_characters(char))
    expected = spoken_characters(text)
    limits.pop(len(expected), None)  # The final punctuation has no following phrase.
    if not limits:
        return audio

    def invalid(reason: str) -> IntegrationError:
        return IntegrationError(f"无法按标点裁剪停顿：{reason}，请重新生成音频。")

    if not isinstance(subtitle, dict) or not isinstance(subtitle.get("sentences"), list):
        raise invalid("语音服务未返回有效字幕时间戳")
    with wave.open(io.BytesIO(audio), "rb") as source:
        params = source.getparams()
        pcm = source.readframes(params.nframes)
    if params.nchannels != 1 or params.sampwidth != 2 or params.comptype != "NONE":
        raise invalid("音频不是单声道 16 位 PCM")

    # Each interval is a timestamped word, or an entire phrase when words are absent.
    intervals: list[tuple[int, int, int, int]] = []
    actual, position, previous_end = [], 0, 0
    for sentence in subtitle["sentences"]:
        if not isinstance(sentence, dict):
            raise invalid("字幕段格式无效")
        words = sentence.get("words")
        tokens = words if isinstance(words, list) and words else [sentence]
        for token in tokens:
            if not isinstance(token, dict) or not isinstance(token.get("text"), str):
                raise invalid("字幕词格式无效")
            content = spoken_characters(token["text"])
            if not content:
                continue
            start, end = token.get("start_time"), token.get("end_time")
            if type(start) is not int or type(end) is not int or start < 0 or end <= start:
                raise invalid("字幕词时间戳无效")
            first, last = start * params.framerate // 1000, end * params.framerate // 1000
            if first < previous_end or last > params.nframes:
                raise invalid("字幕词时间戳重叠或超出音频范围")
            intervals.append((position, position + len(content), first, last))
            actual.append(content)
            position += len(content)
            previous_end = last
    if "".join(actual) != expected:
        raise invalid("字幕与朗诵正文不一致")

    gaps = {left[1]: (left[3], right[2]) for left, right in zip(intervals, intervals[1:])}
    cuts = []
    for boundary, milliseconds in limits.items():
        if boundary not in gaps:
            raise invalid("标点处缺少可用的字词边界")
        first, last = gaps[boundary]
        keep = milliseconds * params.framerate // 1000
        if last - first > keep:
            cuts.append((first + keep // 2, last - (keep - keep // 2)))
    if not cuts:
        return audio
    chunks, cursor = [], 0
    for first, last in sorted(cuts):
        chunks.append(pcm[cursor * 2 : first * 2])
        cursor = last
    chunks.append(pcm[cursor * 2 :])
    output = io.BytesIO()
    with wave.open(output, "wb") as result:
        result.setparams(params)
        result.writeframes(b"".join(chunks))
    return output.getvalue()
