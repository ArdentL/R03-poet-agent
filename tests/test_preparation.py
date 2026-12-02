"""Real PCM preparation and the independently deployed robot bundle."""

from __future__ import annotations

import os
import struct
import subprocess
import sys
import tempfile
import unittest
import warnings
import wave
from pathlib import Path

import _paths  # noqa: F401

from app.preparation import prepare
from audio.analysis import automatic_regions
from audio.processing import TARGET_PEAK_SAMPLE
from contracts.wire import BUNDLE_FILES, ValidationError, file_sha256, read_json
from robot.bundle import execution_bundle
from robot.model import Config, ManualTask, PlaybackOptions

ROBOT = {
    "ssh": {"host": "unused-offline-host"},
    "remote": {
        "ros_setup": "/ros/setup.bash",
        "interfaces_setup": "/hal/setup.bash",
        "work_dir": "/tmp/poet-test",
        "domain_id": 100,
    },
}


class PreparationTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "source.wav"
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        self.timeline = self.root / "timeline.json"
        self.config = Config.model_validate(ROBOT)
        self.samples = [0] * 2400 + [1000, -1000] * 4800 + [0] * 12000
        with wave.open(str(self.source), "wb") as output:
            output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            output.writeframes(struct.pack(f"<{len(self.samples)}h", *self.samples))
        self.task = ManualTask.model_validate(
            {
                "version": 1,
                "audio": "source.wav",
                "segments": [
                    {
                        "id": "line-1",
                        "start_ms": 100,
                        "end_ms": 500,
                        "expression": "微笑",
                        "action": "欢迎",
                    }
                ],
            }
        )

    def prepare_manual(self) -> Path:
        destination = self.root / "bundle"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            prepare(
                self.task,
                self.root,
                self.config,
                destination,
                self.scratch,
                "job-" + "a" * 32,
                self.timeline,
            )
        return destination

    def validate_isolated(self, bundle: Path) -> subprocess.CompletedProcess[str]:
        if os.name != "posix":
            self.skipTest("The standalone executor runs in the robot's Linux environment")
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        return subprocess.run(
            [
                sys.executable,
                "-S",
                str(bundle / "remote.py"),
                "--bundle",
                str(bundle),
                "--validate",
            ],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_manual_task_preserves_full_pcm_and_packages_independent_runtime(self) -> None:
        source_hash = file_sha256(self.source)
        bundle = self.prepare_manual()
        self.assertEqual({p.name for p in bundle.iterdir()}, BUNDLE_FILES)
        self.assertEqual(source_hash, file_sha256(self.source))
        job = read_json(bundle / "job.json")
        self.assertEqual((job["version"], job["source_version"]), (2, 1))
        self.assertEqual(job["audio"]["frames"], len(self.samples))
        self.assertEqual(job["segments"], [segment.model_dump() for segment in self.task.segments])
        with wave.open(str(bundle / "audio.wav"), "rb") as stream:
            pcm = stream.readframes(stream.getnframes())
            values = struct.unpack(f"<{len(self.samples)}h", pcm)
        self.assertEqual(max(abs(v) for v in values), TARGET_PEAK_SAMPLE)
        self.assertEqual(values[:2400], (0,) * 2400)
        self.assertEqual(values[-12000:], (0,) * 12000)
        result = self.validate_isolated(bundle)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"state": "bundle_validated"', result.stdout)

    def test_replay_refreshes_old_executor_without_modifying_source(self) -> None:
        bundle = self.prepare_manual()
        old_executor = b"# old executor with STOP at sentence boundaries\n"
        (bundle / "remote.py").write_bytes(old_executor)
        target = self.root / "replay"
        execution_bundle(bundle, target, "job-" + "b" * 32, PlaybackOptions())
        self.assertEqual((bundle / "remote.py").read_bytes(), old_executor)
        self.assertIn(b"class SentenceRunner", (target / "remote.py").read_bytes())
        self.assertEqual((bundle / "audio.wav").read_bytes(), (target / "audio.wav").read_bytes())

    def test_pause_detection_uses_observed_gaps_and_rejects_missing_boundaries(self) -> None:
        class Detector:
            def __init__(self, mode: int) -> None:
                pass

            def is_speech(self, frame: bytes, sample_rate: int) -> bool:
                return any(frame)

        speech = struct.pack("<h", 1000) * 9600
        pause = b"\0\0" * 4800
        regions = automatic_regions(speech + pause + speech, 2, Detector)
        self.assertEqual(len(regions), 2)
        self.assertLessEqual(regions[0].end_ms, 630)
        self.assertGreaterEqual(regions[1].start_ms, 870)
        with self.assertRaisesRegex(ValidationError, "reliable"):
            automatic_regions(speech + speech, 2, Detector)


if __name__ == "__main__":
    unittest.main()
