"""Shared preparation flow for web synthesis and existing-audio CLI tasks."""

from __future__ import annotations

from pathlib import Path

from audio.analysis import analyze
from audio.processing import normalize_peak
from contracts import AnalyzedAudio, Region
from robot.bundle import build_bundle
from robot.model import AutomaticTask, Config, Job, Task


def analyze_task(
    task: Task, task_dir: Path, config: Config, scratch: Path, timeline_path: Path
) -> AnalyzedAudio:
    source = (task_dir / Path(task.audio).expanduser()).resolve()
    manual = (
        None
        if isinstance(task, AutomaticTask)
        else [Region(start_ms=s.start_ms, end_ms=s.end_ms) for s in task.segments]
    )
    count = len(task.sequence) if isinstance(task, AutomaticTask) else len(task.segments)
    return analyze(
        source, count, scratch, timeline_path, ffmpeg=config.audio.ffmpeg, manual_regions=manual
    )


def prepare(
    task: Task,
    task_dir: Path,
    config: Config,
    destination: Path,
    scratch: Path,
    job_id: str,
    timeline_path: Path,
) -> Job:
    analyzed = analyze_task(task, task_dir, config, scratch, timeline_path)
    playback_audio = scratch / "playback.wav"
    level = normalize_peak(analyzed.normalized, playback_audio)
    analyzed = analyzed.model_copy(update={"normalized": playback_audio})
    return build_bundle(task, analyzed, level, config.playback, destination, job_id)
