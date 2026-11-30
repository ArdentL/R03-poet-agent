"""One-command analysis, full-audio preparation, robot checks and execution."""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Sequence
from pathlib import Path

from contracts.wire import ValidationError
from robot.client import run_job
from robot.model import AutomaticTask, Job, load_config, load_task

from .preparation import analyze_task, prepare


def preview(job: Job) -> None:
    print(f"Task {job.job_id}: {len(job.segments)} sentence(s)", flush=True)
    for segment in job.segments:
        print(
            f"  {segment.id}: {segment.start_ms}..{segment.end_ms} ms | "
            f"{segment.expression} | action={segment.action}",
            flush=True,
        )
    print(
        f"Full audio: {job.audio.frames / job.audio.sample_rate:.3f}s; "
        "one Audio2Face session, scheduled from player START.",
        flush=True,
    )
    if job.audio_level.input_peak_dbfs is None:
        print("Audio: digital silence; no gain applied.", flush=True)
    else:
        print(
            f"Audio peak: {job.audio_level.input_peak_dbfs:.1f} → -1.0 dBFS; "
            f"automatic gain {job.audio_level.applied_db:+.1f} dB.",
            flush=True,
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("analyze", "prepare", "run"))
    parser.add_argument("task", type=Path)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="prepare: new output directory")
    parser.add_argument("--yes", action="store_true", help="run: skip confirmation")
    parser.add_argument(
        "--check", action="store_true", help="run: upload and query inventory, no playback"
    )
    parser.add_argument("--keep-remote", action="store_true", help="run: retain uploaded job files")
    parser.add_argument("--report", type=Path, help="run: local JSONL report path")
    parser.add_argument(
        "--timeline", type=Path, help="editable analysis cache; default TASK.timeline.json"
    )
    args = parser.parse_args(argv)
    if args.command == "prepare" and (
        not args.output or args.check or args.yes or args.keep_remote or args.report
    ):
        parser.error("prepare requires --output and does not accept run options")
    if args.command == "run" and args.output:
        parser.error("--output is only used by prepare")
    if args.command == "analyze" and (
        args.output or args.check or args.yes or args.keep_remote or args.report
    ):
        parser.error("analyze accepts --timeline, not prepare/run options")
    try:
        task = load_task(args.task)
        config = load_config(args.config)
        job_id = "job-" + uuid.uuid4().hex
        timeline_path = (args.timeline or args.task.with_suffix(".timeline.json")).resolve()
        if timeline_path == args.task.resolve() or timeline_path == args.config.resolve():
            raise ValidationError("Timeline must not overwrite the task or configuration")
        with tempfile.TemporaryDirectory(prefix="robot-poet-") as temporary:
            scratch = Path(temporary)
            if args.command == "analyze":
                analyzed = analyze_task(
                    task, args.task.resolve().parent, config, scratch, timeline_path
                )
                print(analyzed.timeline.model_dump_json(indent=2))
                count = len(analyzed.timeline.regions)
                print(
                    f"Preview: {timeline_path}; {count} sentence(s), full audio {analyzed.info.duration:.3f}s"
                )
                if isinstance(task, AutomaticTask) and count != len(task.sequence):
                    print(
                        f"Count mismatch: sequence={len(task.sequence)}; edit regions before prepare/run.",
                        file=sys.stderr,
                    )
                    return 1
                return 0
            bundle = args.output.resolve() if args.output else scratch / "bundle"
            job = prepare(
                task, args.task.resolve().parent, config, bundle, scratch, job_id, timeline_path
            )
            preview(job)
            if args.command == "prepare":
                print(f"Prepared offline: {bundle}")
                return 0
            if not args.check and not args.yes:
                if not sys.stdin.isatty():
                    raise ValidationError(
                        "Interactive confirmation requires a terminal; use --yes for unattended execution"
                    )
                if input("Upload to robot and start? [y/N] ").strip().lower() != "y":
                    print("Cancelled before SSH connection.")
                    return 130
            report_path = args.report or Path(".robot-poet/reports") / (job_id + ".jsonl")
            try:
                result = run_job(
                    config,
                    bundle,
                    job,
                    scratch / "upload.tar",
                    report_path,
                    check_only=args.check,
                    keep_remote=args.keep_remote,
                    on_output=lambda line: print(line, flush=True),
                )
            except BaseException:
                print(
                    f"Remote work directory: {config.remote.work_dir}/{job.job_id}; "
                    "files may remain after interruption.",
                    file=sys.stderr,
                )
                raise
            finally:
                print(f"Local report: {report_path}", flush=True)
            if result.error:
                print(result.error, file=sys.stderr)
            if result.cleanup_warning:
                print(result.cleanup_warning, file=sys.stderr)
            if result.state in {"unknown", "cancelled"}:
                print(
                    f"Execution {result.state}; not replayed. Remote work directory: "
                    f"{config.remote.work_dir}/{job.job_id}",
                    file=sys.stderr,
                )
            return result.returncode

    except KeyboardInterrupt:
        print("Cancelled; any in-flight playback outcome is unknown.", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
