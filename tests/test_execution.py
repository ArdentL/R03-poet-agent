"""Execution failure semantics without SSH, ROS or robot motion."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import _paths  # noqa: F401

from contracts import ExecutionEvent, ExecutionResult
from robot.client import run_job
from robot.model import Config, Job

ROBOT = {
    "ssh": {"host": "test"},
    "remote": {
        "ros_setup": "/ros/setup.bash",
        "interfaces_setup": "/hal/setup.bash",
        "work_dir": "/tmp/poet-test",
        "domain_id": 100,
    },
}


class ExecutionTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.config = Config.model_validate(ROBOT)
        self.job = Job.model_validate(
            {
                "version": 2,
                "source_version": 2,
                "job_id": "job-" + "a" * 32,
                "playback": {},
                "segments": [
                    {
                        "id": "sentence-0001",
                        "start_ms": 0,
                        "end_ms": 500,
                        "expression": "微笑",
                        "action": "欢迎",
                    }
                ],
                "audio_level": {"input_peak_dbfs": -8.0, "applied_db": 7.0},
                "audio": {"frames": 24000, "sha256": "0" * 64},
            }
        )
        self.events: list[ExecutionEvent] = []
        self.cancel = threading.Event()
        self.addCleanup(patch.stopall)
        self.stage = patch("robot.client.transport.stage").start()
        self.cleanup = patch("robot.client.transport.cleanup").start()
        self.run = patch("robot.client.transport.run").start()

    def execute(self) -> ExecutionResult:
        return run_job(
            self.config,
            self.root / "bundle",
            self.job,
            self.root / "upload.tar",
            self.root / "report.jsonl",
            cancel=self.cancel,
            on_event=self.events.append,
        )

    def report(self) -> list[dict]:
        return [json.loads(line) for line in (self.root / "report.jsonl").read_text().splitlines()]

    def test_upload_failure_stops_before_execution(self) -> None:
        self.stage.side_effect = RuntimeError("upload refused")
        with self.assertRaisesRegex(RuntimeError, "upload refused"):
            self.execute()
        self.run.assert_not_called()
        self.cleanup.assert_not_called()
        self.assertEqual(self.report()[-1]["state"], "upload_failed")

    def test_missing_final_event_is_unknown_without_cleanup_or_replay(self) -> None:
        self.run.return_value = (0, False)
        result = self.execute()
        self.assertEqual((result.state, result.returncode), ("unknown", 1))
        self.run.assert_called_once()
        self.cleanup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
