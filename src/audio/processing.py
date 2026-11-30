"""PCM validation, conversion and peak normalization, independent of robot configuration."""

from __future__ import annotations

import io
import math
import shutil
import struct
import subprocess
import sys
import wave
from array import array
from pathlib import Path

from contracts import AudioInfo, AudioLevel
from contracts.wire import MAX_PCM_BYTES, PLAYBACK_RATE, ValidationError

TARGET_PEAK_DBFS = -1.0
TARGET_PEAK_SAMPLE = int(32768 * 10 ** (TARGET_PEAK_DBFS / 20))


def pcm_samples(raw: bytes) -> array:
    samples = array("h", raw)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def wav_info(path: Path) -> AudioInfo:
    with wave.open(str(path), "rb") as source:
        channels, width, rate, frames, codec, _ = source.getparams()
        if codec != "NONE" or width != 2 or channels not in (1, 2) or not 8000 <= rate <= 96000:
            raise ValidationError("Audio must be PCM S16LE WAV, 1 or 2 channels, 8000..96000 Hz")
        if not frames or frames * channels * width > MAX_PCM_BYTES:
            raise ValidationError("Empty audio or PCM exceeds 128 MiB")
        actual = sum(len(chunk) for chunk in iter(lambda: source.readframes(65536), b""))
        if actual != frames * channels * width:
            raise ValidationError("WAV is truncated or its frame count is invalid")
    return AudioInfo(sample_rate=rate, channels=channels, frames=frames)


def find_ffmpeg(override: str | None = None) -> str:
    if override:
        executable = shutil.which(override)
        if not executable:
            raise ValidationError(f"Configured FFmpeg executable not found: {override}")
        return executable
    if executable := shutil.which("ffmpeg"):
        return executable
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def normalize(
    source: Path, destination: Path, ffmpeg: str | None = None, *, rate: int = PLAYBACK_RATE
) -> AudioInfo:
    try:
        info = wav_info(source)
    except (wave.Error, EOFError, ValidationError):
        info = None
    if info is not None and info.sample_rate == rate and info.channels == 1:
        shutil.copyfile(source, destination)
    else:
        cap_seconds = min(3601, MAX_PCM_BYTES / (rate * 2))
        result = subprocess.run(
            [
                find_ffmpeg(ffmpeg),
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-i",
                str(source),
                "-map",
                "0:a:0",
                "-vn",
                "-acodec",
                "pcm_s16le",
                "-ar",
                str(rate),
                "-ac",
                "1",
                "-t",
                str(cap_seconds),
                str(destination),
            ],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if result.returncode:
            raise ValidationError(f"FFmpeg failed: {result.stderr[-2000:]}")
        if wav_info(destination).duration >= cap_seconds - 0.001:
            raise ValidationError("Decoded audio exceeds duration/size limit")
    return wav_info(destination)


def normalize_peak(source: Path, destination: Path) -> AudioLevel:
    """Constant gain to -1 dBFS; digital silence stays silent and frame count stays exact."""
    with wave.open(str(source), "rb") as stream:
        peak = max(
            (
                max(abs(v) for v in pcm_samples(raw))
                for raw in iter(lambda: stream.readframes(65536), b"")
            ),
            default=0,
        )
        input_dbfs = 20 * math.log10(peak / 32768) if peak else None
        factor = TARGET_PEAK_SAMPLE / peak if peak else 1.0
        stream.rewind()
        with wave.open(str(destination), "wb") as output:
            output.setparams(stream.getparams())
            for raw in iter(lambda: stream.readframes(65536), b""):
                scaled = array("h", (round(v * factor) for v in pcm_samples(raw)))
                if sys.byteorder != "little":
                    scaled.byteswap()
                output.writeframesraw(scaled.tobytes())
    return AudioLevel(input_peak_dbfs=input_dbfs, applied_db=20 * math.log10(factor))


def robot_wav(audio: bytes) -> bytes:
    with wave.open(io.BytesIO(audio), "rb") as source:
        channels = source.getnchannels()
        frame_count = source.getnframes()
        if (
            source.getsampwidth() != 2
            or source.getframerate() != 24000
            or channels not in (1, 2)
            or frame_count == 0
        ):
            raise ValueError("Unsupported robot WAV format")
        frames = source.readframes(frame_count)
        if len(frames) != frame_count * channels * 2:
            raise ValueError("Incomplete WAV frames")
    if channels == 1:
        return audio
    mono = bytearray(frame_count * 2)
    for index, (left, right) in enumerate(struct.iter_unpack("<hh", frames)):
        struct.pack_into("<h", mono, index * 2, (left + right) // 2)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(24000)
        output.writeframes(mono)
    return buffer.getvalue()
