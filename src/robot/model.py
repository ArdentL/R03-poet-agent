"""Robot configuration and versioned task/bundle formats."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

from pydantic import BaseModel, Field, TypeAdapter, field_validator, model_validator
from typing_extensions import Self

from contracts import (
    AudioConfig,
    AudioLevel,
    Model,
    Region,
    Seconds,
    SequenceEntry,
    validate_regions,
)
from contracts.wire import PLAYBACK_RATE, read_json, write_json


class Segment(SequenceEntry, Region):
    id: Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


class ManualTask(Model):
    version: Literal[1]
    audio: Annotated[str, Field(min_length=1, max_length=4096)]
    segments: Annotated[list[Segment], Field(min_length=1, max_length=256)]

    @model_validator(mode="after")
    def ordered(self) -> Self:
        validate_regions(list(self.segments))
        if len({s.id for s in self.segments}) != len(self.segments):
            raise ValueError("Duplicate segment id")
        return self


class AutomaticTask(Model):
    version: Literal[2]
    audio: Annotated[str, Field(min_length=1, max_length=4096)]
    sequence: Annotated[list[SequenceEntry], Field(min_length=1, max_length=256)]


Task = ManualTask | AutomaticTask
TASK_ADAPTER = TypeAdapter(Annotated[Task, Field(discriminator="version")])


class PlaybackOptions(Model):
    expression_offset_ms: Annotated[int, Field(ge=-5000, le=5000)] = 0
    action_offset_ms: Annotated[int, Field(ge=-5000, le=5000)] = 0
    start_timeout: Seconds = 30
    end_timeout: Seconds = 120
    action_timeout: Seconds = 30
    discovery_timeout: Seconds = 10
    service_timeout: Seconds = 5
    lease_timeout: Seconds = 10


class SshConfig(Model):
    host: Annotated[
        str, Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.:%-]*$")
    ]
    user: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]+$")] | None = None
    port: Annotated[int, Field(ge=1, le=65535)] = 22
    identity_file: str | None = None
    known_hosts_file: str | None = None
    connect_timeout: Annotated[int, Field(ge=1, le=120)] = 10


class RemoteConfig(Model):
    ros_setup: str
    interfaces_setup: str
    work_dir: str
    domain_id: Annotated[int, Field(ge=0, le=232)]
    python: Annotated[str, Field(pattern=r"^[A-Za-z0-9_./+][A-Za-z0-9_./+-]*$")] = "python3"
    container: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")] | None = None
    dds_profile: str | None = None

    @field_validator("ros_setup", "interfaces_setup", "work_dir", "dds_profile")
    @classmethod
    def absolute_path(cls, value: str | None) -> str | None:
        if value is not None:
            path = PurePosixPath(value)
            if (
                not path.is_absolute()
                or ".." in path.parts
                or value.startswith("//")
                or re.search(r"[\x00-\x1f\x7f]", value)
            ):
                raise ValueError("Expected absolute POSIX path without '..' or control characters")
        return value

    @field_validator("work_dir")
    @classmethod
    def dedicated_directory(cls, value: str) -> str:
        if PurePosixPath(value) == PurePosixPath("/"):
            raise ValueError("work_dir must be a dedicated directory")
        return value


class Config(Model):
    ssh: SshConfig
    remote: RemoteConfig
    audio: AudioConfig = Field(default_factory=AudioConfig)
    playback: PlaybackOptions = Field(default_factory=PlaybackOptions)


class BundleAudio(Model):
    file: Literal["audio.wav"] = "audio.wav"
    frames: Annotated[int, Field(gt=0, le=PLAYBACK_RATE * 3600)]
    sample_rate: Literal[24000] = PLAYBACK_RATE
    channels: Literal[1] = 1
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Job(Model):
    version: Literal[2] = 2
    source_version: Literal[1, 2]
    job_id: Annotated[str, Field(pattern=r"^job-[0-9a-f]{32}$")]
    playback: PlaybackOptions
    segments: Annotated[list[Segment], Field(min_length=1, max_length=256)]
    audio_level: AudioLevel
    audio: BundleAudio

    @model_validator(mode="after")
    def ordered(self) -> Self:
        validate_regions(list(self.segments), self.audio.frames, self.audio.sample_rate)
        if len({s.id for s in self.segments}) != len(self.segments):
            raise ValueError("Duplicate segment id")
        return self


def load_task(path: Path) -> Task:
    return TASK_ADAPTER.validate_python(read_json(path))


def load_config(path: Path) -> Config:
    config = Config.model_validate(read_json(path))
    for field in ("identity_file", "known_hosts_file"):
        value = getattr(config.ssh, field)
        if value:
            setattr(
                config.ssh, field, str((path.resolve().parent / Path(value).expanduser()).resolve())
            )
    return config


def save_model(path: Path, model: BaseModel) -> None:
    write_json(path, model.model_dump(mode="json"))
