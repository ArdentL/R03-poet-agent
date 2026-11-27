"""One model call, three stages, regeneration and no repeated playback."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from poet_app.llm import ModelConnection, ModelSettings
from poet_app.performance import PerformanceManager
from poet_app.poetry import Poem, PoetrySpec, generate_plan, render_prompt
from robot_poet.model import BundleAudio, Config, Job, RobotInventory, Segment, save_model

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
    "lines": [
        {"text": "春眠不觉晓。", "direction": "温柔舒缓。", "expression": "微笑", "action": "欢迎"}
    ],
}
INVENTORY = RobotInventory(expressions=["微笑"], actions=["欢迎", "手垂下", "自检"])
REQUEST = {"id": "job-" + "a" * 32, "topic": "春晓"}
LLM = ModelSettings(
    deepseek=ModelConnection(
        base_url="https://api.deepseek.com", model="deepseek-flash", api_key="test"
    )
)


class PerformanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.config_path = self.root / "robot.json"
        self.config_path.write_text(json.dumps(ROBOT), encoding="utf-8")
        self.manager = PerformanceManager(self.root / "jobs", self.config_path)
        self.addCleanup(patch.stopall)
        self.addCleanup(self.manager.close)
        patch("poet_app.performance.configured_key", return_value="test-key").start()
        patch("poet_app.performance.transport.inventory", return_value=INVENTORY).start()
        self.llm = patch("poet_app.poetry.call_model", return_value=json.dumps(PLAN)).start()
        self.audio = patch("poet_app.performance.synthesize", return_value=b"test-wav").start()
        self.prepared = Job(
            job_id=REQUEST["id"],
            source_version=2,
            playback=Config.model_validate(ROBOT).playback,
            audio=BundleAudio(frames=96000, sha256="0" * 64),
            audio_level={"input_peak_dbfs": -8.0, "applied_db": 7.0},
            segments=[
                Segment(
                    id="sentence-0001", start_ms=300, end_ms=3000, expression="微笑", action="欢迎"
                )
            ],
        )

        def prepare(*args: Any, **kwargs: Any) -> Job:
            args[3].mkdir()
            save_model(args[3] / "job.json", self.prepared)
            return self.prepared

        patch("poet_app.performance.prepare", side_effect=prepare).start()

    def finish(self) -> None:
        assert self.manager.worker is not None
        self.manager.worker.join(timeout=3)
        self.assertFalse(self.manager.worker.is_alive())

    def test_three_stages_call_model_once_and_never_replay(self) -> None:
        def run(*args: Any, **kwargs: Any) -> int:
            for event in [
                {"type": "player", "state": "START"},
                {"type": "segment", "state": "running", "id": "sentence-0001"},
                {"type": "action", "state": "ended", "action_id": "test-action", "name": "欢迎"},
                {"type": "job", "state": "succeeded"},
            ]:
                kwargs["on_event"](event)
            return 0

        with patch("poet_app.performance.run_job", side_effect=run) as execute:
            self.manager.generate(REQUEST, LLM)
            self.finish()
            self.assertEqual(self.manager.get().state, "ready")
            self.audio.assert_not_called()
            execute.assert_not_called()
            with self.assertRaises(ValueError):
                self.manager.play(REQUEST["id"])
            self.manager.audio(REQUEST["id"])
            self.finish()
            self.assertEqual(self.manager.get().state, "audio_ready")
            execute.assert_not_called()
            self.manager.audio(REQUEST["id"])
            self.assertEqual(self.audio.call_count, 1)
            self.manager = PerformanceManager(self.root / "jobs", self.config_path)
            self.manager.play(REQUEST["id"])
            self.finish()
            result = self.manager.get()
            self.assertEqual(result.state, "succeeded")
            self.assertEqual(result.actions["test-action"].state, "ended")
            self.manager.play(REQUEST["id"])
            self.manager.generate(REQUEST, ModelSettings())
            self.assertEqual(self.llm.call_count, 1)
            self.assertEqual(self.audio.call_count, 1)
            self.assertEqual(execute.call_count, 1)
            task = json.loads((self.root / "jobs" / result.id / "task.json").read_text())
            self.assertEqual(task["sequence"], [{"expression": "微笑", "action": "欢迎"}])
            prompt = self.audio.call_args.args[0]
            self.assertIn("春眠不觉晓。", prompt)
            self.assertIn("温柔舒缓。", prompt)
            self.assertNotIn("微笑", prompt)
            self.assertNotIn("欢迎", prompt)

    def test_missing_action_is_regenerated_without_fallback(self) -> None:
        missing = PLAN | {"lines": [PLAN["lines"][0] | {"action": None}]}
        self.llm.side_effect = [json.dumps(missing), json.dumps(PLAN)]
        self.manager.generate(REQUEST, LLM)
        self.finish()
        self.assertEqual(self.manager.get().state, "ready")
        self.assertEqual(self.llm.call_count, 2)
        self.assertIn("遗漏身体动作", self.llm.call_args.args[1][-1]["content"])
        self.audio.assert_not_called()

    def test_invalid_plan_stops_before_audio(self) -> None:
        missing = PLAN | {"lines": [PLAN["lines"][0] | {"action": None}]}
        self.llm.return_value = json.dumps(missing)
        self.manager.generate(REQUEST, LLM)
        self.finish()
        self.assertEqual(self.manager.get().state, "failed")
        self.assertIn("连续三次", self.manager.get().message)
        self.audio.assert_not_called()

    def test_cancel_during_generation_does_not_advance(self) -> None:
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def generate(*args: Any, **kwargs: Any) -> str:
            entered.set()
            release.wait(timeout=2)
            return json.dumps(PLAN)

        self.llm.side_effect = generate
        self.manager.generate(REQUEST, LLM)
        self.assertTrue(entered.wait(timeout=2))
        self.manager.cancel(REQUEST["id"])
        release.set()
        self.finish()
        self.assertEqual(self.manager.get().state, "cancelled")
        self.audio.assert_not_called()

    def test_supplied_text_and_required_fields(self) -> None:
        spec = PoetrySpec(topic="春晓", source_text="春眠不觉晓，处处闻啼鸟。")
        with self.assertRaisesRegex(ValueError, "原文"):
            generate_plan(spec, INVENTORY, LLM, threading.Event())
        with self.assertRaises(ValueError):
            Poem.model_validate(
                PLAN
                | {"lines": [{"text": "春眠不觉晓。", "direction": "轻柔", "expression": "微笑"}]}
            )
        prompt = render_prompt(PoetrySpec(topic="春晓"), Poem.model_validate(PLAN))
        self.assertNotIn("start", prompt)


if __name__ == "__main__":
    unittest.main()
