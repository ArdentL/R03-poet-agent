"""Shared value objects; no application, provider or robot implementation imports."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from typing_extensions import Self

from .wire import ACTION_NAMES, PLAYBACK_RATE, ValidationError


class IntegrationError(ValueError):
    """Service failure safe to display to the local user."""


Name = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$")]
Milliseconds = Annotated[int, Field(ge=0, le=3_600_000)]
Seconds = Annotated[float, Field(ge=1, le=3600)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def integer_literals(cls, value: object) -> object:
        # Literal[1] otherwise accepts True because Python considers them equal.
        if isinstance(value, dict):
            for key in ("version", "source_version", "sample_rate", "channels"):
                if key in cls.model_fields and key in value and type(value[key]) is not int:
                    raise ValueError(f"{key}: expected an integer")
        return value


class SequenceEntry(Model):
    expression: Name
    action: str | None = None

    @field_validator("expression")
    @classmethod
    def nonblank_expression(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Expression must not be blank")
        return value

    @field_validator("action")
    @classmethod
    def known_action(cls, value: str | None) -> str | None:
        if value is not None and value not in ACTION_NAMES:
            raise ValueError(f"Unsupported action: {value}")
        return value


class RobotInventory(Model):
    expressions: Annotated[list[Name], Field(min_length=1)]
    actions: list[Name]


class Region(Model):
    start_ms: Milliseconds
    end_ms: Annotated[int, Field(ge=1, le=3_600_000)]

    @model_validator(mode="after")
    def nonempty(self) -> Self:
        if self.end_ms <= self.start_ms:
            raise ValueError("Region must be nonempty")
        return self


def validate_regions(
    regions: list[Region], frames: int | None = None, rate: int = PLAYBACK_RATE
) -> None:
    previous = 0
    for region in regions:
        if region.start_ms < previous:
            raise ValidationError("Regions must be ordered and nonoverlapping")
        if frames is not None and region.end_ms * rate > frames * 1000:
            raise ValidationError("Timeline exceeds full audio")
        previous = region.end_ms


class AudioConfig(Model):
    ffmpeg: str | None = None


class AudioInfo(Model):
    sample_rate: Annotated[int, Field(ge=8000, le=96000)]
    channels: Literal[1, 2]
    frames: Annotated[int, Field(gt=0)]

    @property
    def duration(self) -> float:
        return self.frames / self.sample_rate


class Timeline(Model):
    version: Literal[2] = 2
    audio_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    playback_frames: Annotated[int, Field(gt=0)]
    playback_rate: Literal[24000] = PLAYBACK_RATE
    engine: str
    target_count: Annotated[int, Field(ge=1, le=256)]
    regions: Annotated[list[Region], Field(max_length=256)]

    @model_validator(mode="after")
    def ordered(self) -> Self:
        validate_regions(self.regions, self.playback_frames, self.playback_rate)
        return self


class AudioLevel(Model):
    target_peak_dbfs: Literal[-1.0] = -1.0
    input_peak_dbfs: float | None
    applied_db: float


class AnalyzedAudio(Model):
    timeline: Timeline
    normalized: Path
    info: AudioInfo


@dataclass(frozen=True)
class ExecutionEvent:
    kind: str
    state: str
    error: str = ""
    segment_id: str = ""
    action_id: str = ""
    name: str = ""


@dataclass(frozen=True)
class ExecutionResult:
    state: str
    returncode: int
    error: str = ""
    cleanup_warning: str = ""
