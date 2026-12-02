"""Batch generation, explicit selection, audio invalidation and no repeated playback."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import _paths  # noqa: F401

from app.performance import PerformanceManager
from contracts import ExecutionEvent, ExecutionResult, RobotInventory
from poetry.llm import ModelConnection, ModelSettings
from robot.model import BundleAudio, Config, Job, Segment, save_model

ROBOT = {
    "ssh": {"host": "test-robot"},
    "remote": {
        "ros_setup": "/ros/setup.bash",
        "interfaces_setup": "/hal/setup.bash",
        "work_dir": "/tmp/test-poet",
        "domain_id": 100,
    },
}
PLAN = {
    "title": "春晓",
    "author": "孟浩然",
    "era": "唐",
    "source_note": "已有诗词，请核对。",
    "interpretation": "基调清新舒展，春晨鸟鸣中含有惜花之意；末句略收，留一点惋惜。",
    "lines": [
        {
            "text": "春眠不觉晓。",
            "direction": "温柔舒缓。",
            "expression": "微笑",
            "action": "指向左前",
        }
    ],
}
INVENTORY = RobotInventory(
    expressions=["微笑"], actions=["指向左前", "默认_body", "手垂下", "自检"]
)
REQUEST = {"id": "job-" + "a" * 32, "topic": "春晓"}
LLM = ModelSettings(
    deepseek=ModelConnection(
        base_url="https://api.deepseek.com", model="deepseek-flash", api_key="test"
    )
)
PLANS = [
    PLAN
    | {"interpretation": interpretation, "lines": [PLAN["lines"][0] | {"direction": direction}]}
    for interpretation, direction in (
        (PLAN["interpretation"], "温柔舒缓。"),
        ("晨起悠然，逐渐感受鸟鸣的生机。", "明朗轻快。"),
        ("由梦醒时的宁静转入对春光的珍惜。", "沉静含蓄。"),
    )
]
BATCH = {"plans": PLANS}


class PerformanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.config_path = self.root / "robot.json"
        self.config_path.write_text(json.dumps(ROBOT), encoding="utf-8")
        self.manager = PerformanceManager(
            self.root / "jobs", self.config_path, project_root=self.root
        )
        self.addCleanup(patch.stopall)
        self.addCleanup(self.manager.close)
        patch("app.performance.configured_key", return_value="test-key").start()
        patch("app.performance.inventory", return_value=INVENTORY).start()
        self.llm = patch("poetry.planning.call_model", return_value=json.dumps(BATCH)).start()
        self.audio = patch("app.performance.synthesize", return_value=b"test-wav").start()
        self.prepared = Job(
            job_id=REQUEST["id"],
            source_version=2,
            playback=Config.model_validate(ROBOT).playback,
            audio=BundleAudio(frames=96000, sha256="0" * 64),
            audio_level={"input_peak_dbfs": -8.0, "applied_db": 7.0},
            segments=[
                Segment(
                    id="sentence-0001",
                    start_ms=300,
                    end_ms=3600,
                    expression="微笑",
                    action="指向左前",
                )
            ],
        )

        def prepare(*args: Any, **kwargs: Any) -> Job:
            args[3].mkdir()
            save_model(args[3] / "job.json", self.prepared)
            return self.prepared

        patch("app.performance.prepare", side_effect=prepare).start()

    def finish(self) -> None:
        assert self.manager.worker is not None
        self.manager.worker.join(timeout=3)
        self.assertFalse(self.manager.worker.is_alive())

    def test_three_options_require_selection_then_reuse_audio_without_replaying(self) -> None:
        def run(*args: Any, **kwargs: Any) -> ExecutionResult:
            for event in [
                {"type": "player", "state": "START"},
                {"type": "segment", "state": "running", "id": "sentence-0001"},
                {
                    "type": "action",
                    "state": "ended",
                    "action_id": "test-action",
                    "name": "指向左前",
                },
                {"type": "job", "state": "succeeded"},
            ]:
                kwargs["on_event"](
                    ExecutionEvent(
                        kind=event["type"],
                        state=event["state"],
                        segment_id=event.get("id", ""),
                        action_id=event.get("action_id", ""),
                        name=event.get("name", ""),
                    )
                )
            return ExecutionResult("succeeded", 0)

        with patch("app.performance.run_job", side_effect=run) as execute:
            self.manager.generate(REQUEST, LLM)
            self.finish()
            self.assertEqual(self.manager.get().state, "ready")
            self.assertEqual(len(self.manager.get().plans), 3)
            self.assertIsNone(self.manager.get().selected_plan)
            self.assertIsNone(self.manager.get().plan)
            with self.assertRaisesRegex(ValueError, "选择"):
                self.manager.audio(REQUEST["id"], "job-" + "b" * 32)
            self.audio.assert_not_called()
            execute.assert_not_called()
            with self.assertRaises(ValueError):
                self.manager.play(REQUEST["id"], "job-" + "c" * 32)
            self.manager.select(REQUEST["id"], 1)
            self.manager.audio(REQUEST["id"], "job-" + "b" * 32)
            self.finish()
            self.assertEqual(self.manager.get().state, "audio_ready")
            execute.assert_not_called()
            self.manager.audio(REQUEST["id"], "job-" + "b" * 32)
            self.assertEqual(self.audio.call_count, 1)
            self.manager = PerformanceManager(
                self.root / "jobs", self.config_path, project_root=self.root
            )
            self.assertEqual(self.manager.get().selected_plan, 1)
            self.assertEqual(self.manager.get().plan.interpretation, PLANS[1]["interpretation"])
            self.manager.play(REQUEST["id"], "job-" + "c" * 32)
            self.finish()
            result = self.manager.get()
            self.assertEqual(result.state, "succeeded")
            self.assertEqual(result.actions["test-action"].state, "ended")
            self.manager.play(REQUEST["id"], "job-" + "c" * 32)
            self.manager.generate(REQUEST, ModelSettings())
            self.assertEqual(self.llm.call_count, 1)
            self.assertEqual(self.audio.call_count, 1)
            self.assertEqual(execute.call_count, 1)
            task = json.loads(
                self.manager.store.files(result.id, result.audio_attempt.id).task.read_text()
            )
            self.assertEqual(task["sequence"], [{"expression": "微笑", "action": "指向左前"}])
            prompt = self.audio.call_args.args[0]
            self.assertEqual(self.audio.call_args.kwargs["spoken_text"], "春眠不觉晓。")
            self.assertIn("春眠不觉晓。", prompt)
            self.assertIn("明朗轻快。", prompt)
            self.assertIn(PLANS[1]["interpretation"], prompt)
            self.assertIn("不读整体解读", prompt)
            self.assertNotIn("微笑", prompt)
            self.assertNotIn("指向左前", prompt)

    def test_cancel_during_generation_does_not_advance(self) -> None:
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def generate(*args: Any, **kwargs: Any) -> str:
            entered.set()
            release.wait(timeout=2)
            return json.dumps(BATCH)

        self.llm.side_effect = generate
        self.manager.generate(REQUEST, LLM)
        self.assertTrue(entered.wait(timeout=2))
        self.manager.cancel(REQUEST["id"])
        release.set()
        self.finish()
        self.assertEqual(self.manager.get().state, "cancelled")
        self.assertEqual(self.manager.get().plans, [])
        self.audio.assert_not_called()

    def test_switching_plan_invalidates_audio_and_is_rejected_during_synthesis(self) -> None:
        self.manager.generate(REQUEST, LLM)
        self.finish()
        for index in (-1, 3, True):
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.manager.select(REQUEST["id"], index)
        self.manager.select(REQUEST["id"], 0)
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def synthesize(*args: Any, **kwargs: Any) -> bytes:
            entered.set()
            release.wait(timeout=2)
            return b"test-wav"

        self.audio.side_effect = synthesize
        self.manager.audio(REQUEST["id"], "job-" + "b" * 32)
        try:
            self.assertTrue(entered.wait(timeout=2))
            with self.assertRaises(ValueError):
                self.manager.select(REQUEST["id"], 1)
        finally:
            release.set()
            self.finish()
        original_attempt = self.manager.get().audio_attempt
        self.manager.select(REQUEST["id"], 0)
        self.assertEqual(self.manager.get().audio_attempt, original_attempt)
        self.manager.select(REQUEST["id"], 2)
        job = self.manager.get()
        self.assertEqual(job.plan.model_dump(), PLANS[2])
        self.assertFalse(job.audio_ready)
        self.assertIsNone(job.audio_attempt)
        with self.assertRaisesRegex(ValueError, "生成音频"):
            self.manager.play(REQUEST["id"], "job-" + "d" * 32)
        self.manager.audio(REQUEST["id"], "job-" + "c" * 32)
        self.finish()
        self.assertIn(PLANS[2]["interpretation"], self.audio.call_args.args[0])
        self.assertEqual(self.llm.call_count, 1)


if __name__ == "__main__":
    unittest.main()
