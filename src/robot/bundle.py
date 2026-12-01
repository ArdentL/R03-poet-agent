"""Build the robot protocol from prepared audio; no synthesis or signal processing."""

from __future__ import annotations

import shutil
from importlib.resources import files
from pathlib import Path

from contracts import AnalyzedAudio, AudioLevel, validate_regions, wire
from contracts.wire import ValidationError, file_sha256, read_json, write_json

from .model import AutomaticTask, BundleAudio, Job, PlaybackOptions, Segment, Task, save_model


def build_bundle(
    task: Task,
    analyzed: AnalyzedAudio,
    level: AudioLevel,
    playback: PlaybackOptions,
    destination: Path,
    job_id: str,
) -> Job:
    regions, info = analyzed.timeline.regions, analyzed.info
    validate_regions(regions, info.frames, info.sample_rate)
    if isinstance(task, AutomaticTask):
        if len(regions) != len(task.sequence):
            raise ValidationError(
                f"Timeline has {len(regions)} regions but sequence has {len(task.sequence)}; edit the timeline"
            )
        segments = [
            Segment(id=f"sentence-{i + 1:04d}", **region.model_dump(), **entry.model_dump())
            for i, (region, entry) in enumerate(zip(regions, task.sequence, strict=True))
        ]
    else:
        segments = task.segments
    destination.mkdir(parents=True, exist_ok=False)
    try:
        target = destination / "audio.wav"
        shutil.copyfile(analyzed.normalized, target)
        job = Job(
            source_version=task.version,
            job_id=job_id,
            playback=playback,
            segments=segments,
            audio_level=level,
            audio=BundleAudio(frames=info.frames, sha256=file_sha256(target)),
        )
        (destination / "remote.py").write_bytes(
            files("robot.runtime").joinpath("remote.py").read_bytes()
        )
        shutil.copyfile(wire.__file__, destination / "wire.py")
        save_model(destination / "job.json", job)
        write_json(destination / "job.schema.json", Job.model_json_schema())
        return job
    except BaseException:
        shutil.rmtree(destination)
        raise


def execution_bundle(
    source: Path, destination: Path, request_id: str, playback: PlaybackOptions
) -> Job:
    """Keep source artifacts immutable; each explicit execution gets its own identity."""
    shutil.copytree(source, destination)
    job = Job.model_validate(read_json(destination / "job.json"))
    job.job_id = request_id
    job.playback = playback
    save_model(destination / "job.json", job)
    # Older stored bundles may contain the previous STOP-on-boundary executor.
    # Refresh only the execution copy so explicit replays use completion barriers.
    (destination / "remote.py").write_bytes(
        files("robot.runtime").joinpath("remote.py").read_bytes()
    )
    shutil.copyfile(wire.__file__, destination / "wire.py")
    write_json(destination / "job.schema.json", Job.model_json_schema())
    return job
