"""Robot execution lifecycle and protocol translation, independent of web and CLI."""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from contracts import ExecutionEvent, ExecutionResult, RobotInventory
from contracts.wire import JsonObject

from . import transport
from .model import Config, Job

TERMINAL = {"succeeded", "validated", "failed", "unknown", "cancelled"}


def inventory(config: Config) -> RobotInventory:
    """Public read-only capability query used before planning."""
    return transport.inventory(config)


class JobReport:
    """Preserve raw JSONL evidence; expose validated progress separately."""

    def __init__(
        self,
        stream: TextIO,
        on_event: Callable[[ExecutionEvent], None] | None = None,
        on_output: Callable[[str], None] | None = None,
    ) -> None:
        self.stream = stream
        self.on_event = on_event
        self.on_output = on_output
        self.state: str | None = None
        self.error = ""
        self.cleanup_warning = ""

    def record(self, value: JsonObject) -> None:
        self.stream.write(json.dumps(value, ensure_ascii=False) + "\n")
        self.stream.flush()
        kind, state = value.get("type"), value.get("state")
        if not isinstance(kind, str) or not isinstance(state, str):
            return
        if kind not in {"job", "local", "player", "segment", "action"}:
            return
        if any(
            not isinstance(value.get(key, ""), str) for key in ("error", "id", "action_id", "name")
        ):
            return
        event = ExecutionEvent(
            kind=kind,
            state=state,
            error=value.get("error", ""),
            segment_id=value.get("id", ""),
            action_id=value.get("action_id", ""),
            name=value.get("name", ""),
        )
        if kind == "job" and state in TERMINAL:
            self.state, self.error = state, event.error
        elif kind == "local" and state in {"unknown", "cancelled", "upload_failed"}:
            self.state = "failed" if state == "upload_failed" else state
            self.error = event.error
        elif kind == "local" and state == "cleanup_failed":
            self.cleanup_warning = "远端文件清理失败，已保留报告。"
        if self.on_event is not None:
            self.on_event(event)

    def on_line(self, line: str) -> None:
        if self.on_output is not None:
            self.on_output(line)
        try:
            value = json.loads(line)
        except ValueError:
            self.record({"type": "remote_output", "text": line})
            return
        if not isinstance(value, dict):
            self.record({"type": "remote_output", "value": value})
            return
        self.record(value)

    def result(self, returncode: int) -> ExecutionResult:
        return ExecutionResult(
            self.state or "unknown", returncode, self.error, self.cleanup_warning
        )


def run_job(
    config: Config,
    bundle: Path,
    job: Job,
    archive_path: Path,
    report_path: Path,
    *,
    check_only: bool = False,
    keep_remote: bool = False,
    cancel: threading.Event | None = None,
    on_event: Callable[[ExecutionEvent], None] | None = None,
    on_output: Callable[[str], None] | None = None,
) -> ExecutionResult:
    """Upload once, execute once, retain evidence for uncertain or cancelled outcomes."""
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("x", encoding="utf-8") as stream:
        report = JobReport(stream, on_event, on_output)
        report.record(
            {"type": "local", "job_id": job.job_id, "state": "prepared", "check_only": check_only}
        )
        staged = False
        try:
            if cancel is not None and cancel.is_set():
                report.record({"type": "local", "state": "cancelled"})
                return report.result(130)
            transport.stage(config, bundle, job.job_id, archive_path)
            staged = True
            report.record({"type": "local", "state": "uploaded"})
            if cancel is not None and cancel.is_set():
                report.record({"type": "local", "state": "cancelled"})
                try:
                    transport.cleanup(config, job.job_id)
                except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    report.record({"type": "local", "state": "cleanup_failed", "error": str(exc)})
                return report.result(130)
            code, cancelled = transport.run(
                config, job.job_id, report.on_line, check_only, cancel=cancel
            )
            if code == 255 or report.state is None:
                report.record(
                    {
                        "type": "local",
                        "state": "unknown",
                        "error": "SSH lost or no final executor result; not replayed",
                    }
                )
                return report.result(1)
            if not keep_remote and report.state not in {"unknown", "cancelled"}:
                try:
                    transport.cleanup(config, job.job_id)
                except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    report.record({"type": "local", "state": "cleanup_failed", "error": str(exc)})
                else:
                    report.record({"type": "local", "state": "cleaned"})
            return report.result(
                130
                if cancelled
                else 0
                if code == 0 and report.state in {"succeeded", "validated"}
                else 1
            )
        except BaseException as exc:
            report.record(
                {
                    "type": "local",
                    "state": "unknown" if staged else "upload_failed",
                    "error": str(exc),
                }
            )
            raise
