"""File storage for performance records and immutable attempt artifacts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from contracts.wire import read_json, write_json


@dataclass(frozen=True)
class AttemptFiles:
    directory: Path

    @property
    def bundle(self) -> Path:
        return self.directory / "bundle"

    @property
    def audio(self) -> Path:
        return self.directory / "audio.wav"

    @property
    def task(self) -> Path:
        return self.directory / "task.json"

    @property
    def timeline(self) -> Path:
        return self.directory / "task.timeline.json"

    @property
    def archive(self) -> Path:
        return self.directory / "upload.tar"

    @property
    def report(self) -> Path:
        return self.directory / "report.jsonl"


class PerformanceStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def records(self) -> list[dict[str, Any]]:
        paths = sorted(
            self.directory.glob("job-*/performance.json"), key=lambda p: p.stat().st_mtime
        )
        return [read_json(path) for path in paths]

    def exists(self, job_id: str) -> bool:
        return (self.directory / job_id / "performance.json").exists()

    def load(self, job_id: str) -> dict[str, Any]:
        return read_json(self.directory / job_id / "performance.json")

    def save(self, job: BaseModel) -> None:
        data = job.model_dump(mode="json")
        write_json(self.directory / data["id"] / "performance.json", data)

    def save_prompt(self, job_id: str, prompt: str) -> None:
        (self.directory / job_id / "tts-prompt.txt").write_text(prompt, encoding="utf-8")

    def files(self, job_id: str, attempt_id: str | None = None) -> AttemptFiles:
        folder = self.directory / job_id
        return AttemptFiles(folder / "attempts" / attempt_id if attempt_id else folder)

    def create_attempt(self, job_id: str, attempt_id: str) -> AttemptFiles:
        files = self.files(job_id, attempt_id)
        files.directory.mkdir(parents=True, exist_ok=False)
        return files

    def save_audio(self, files: AttemptFiles, audio: bytes) -> None:
        files.audio.write_bytes(audio)

    def save_task(self, files: AttemptFiles, task: BaseModel) -> None:
        write_json(files.task, task.model_dump(mode="json"))

    def read_audio(self, job_id: str, attempt_id: str | None) -> bytes:
        return self.files(job_id, attempt_id).audio.read_bytes()
