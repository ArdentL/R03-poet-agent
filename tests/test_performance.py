"""Generation, independent review, three stages and no repeated playback."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import _paths  # noqa: F401

from app.performance import Performance, PerformanceManager
from contracts import ExecutionEvent, ExecutionResult, IntegrationError, RobotInventory
from poetry.llm import ModelConnection, ModelSettings
from poetry.model import Poem, PoetrySpec
from poetry.planning import (
    PERFORMANCE_ACTIONS,
    generate_plan,
    performance_capabilities,
    render_prompt,
)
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
APPROVAL = {"approved": True, "summary": "诗意与演绎安排一致，方案可用。", "issues": []}
REJECTION = {
    "approved": False,
    "summary": "演绎安排不贴合诗意。",
    "issues": ["第 1 句语气过于激昂，请改为轻柔舒展，并调整表情与动作。"],
}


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
        self.llm = patch("poetry.planning.call_model", return_value=json.dumps(PLAN)).start()
        self.reviewer = patch(
            "poetry.reviewing.call_model", return_value=json.dumps(APPROVAL)
        ).start()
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

    def test_three_stages_generate_and_review_once_and_never_replay(self) -> None:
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
            self.audio.assert_not_called()
            execute.assert_not_called()
            with self.assertRaises(ValueError):
                self.manager.play(REQUEST["id"], "job-" + "c" * 32)
            self.manager.audio(REQUEST["id"], "job-" + "b" * 32)
            self.finish()
            self.assertEqual(self.manager.get().state, "audio_ready")
            execute.assert_not_called()
            self.manager.audio(REQUEST["id"], "job-" + "b" * 32)
            self.assertEqual(self.audio.call_count, 1)
            self.manager = PerformanceManager(
                self.root / "jobs", self.config_path, project_root=self.root
            )
            self.assertEqual(self.manager.get().plan.interpretation, PLAN["interpretation"])
            self.manager.play(REQUEST["id"], "job-" + "c" * 32)
            self.finish()
            result = self.manager.get()
            self.assertEqual(result.state, "succeeded")
            self.assertEqual(result.actions["test-action"].state, "ended")
            self.manager.play(REQUEST["id"], "job-" + "c" * 32)
            self.manager.generate(REQUEST, ModelSettings())
            self.assertEqual(self.llm.call_count, 1)
            self.assertEqual(self.reviewer.call_count, 1)
            self.assertEqual(self.audio.call_count, 1)
            self.assertEqual(execute.call_count, 1)
            task = json.loads(
                self.manager.store.files(result.id, result.audio_attempt.id).task.read_text()
            )
            self.assertEqual(task["sequence"], [{"expression": "微笑", "action": "指向左前"}])
            prompt = self.audio.call_args.args[0]
            self.assertIn("春眠不觉晓。", prompt)
            self.assertIn("温柔舒缓。", prompt)
            self.assertIn(PLAN["interpretation"], prompt)
            self.assertIn("不读整体解读", prompt)
            self.assertNotIn("微笑", prompt)
            self.assertNotIn("指向左前", prompt)

    def test_explicit_replays_use_unique_jobs_and_reports_without_regeneration(self) -> None:
        self.manager.generate(REQUEST, LLM)
        self.finish()
        self.manager.audio(REQUEST["id"], "job-" + "b" * 32)
        self.finish()
        run_ids: list[str] = []

        def run(*args: Any, **kwargs: Any) -> ExecutionResult:
            run_ids.append(args[2].job_id)
            with args[4].open("x", encoding="utf-8") as report:
                report.write("test report")
            kwargs["on_event"](ExecutionEvent(kind="job", state="succeeded"))
            return ExecutionResult("succeeded", 0)

        with patch("app.performance.run_job", side_effect=run):
            for char in ("c", "d"):
                request_id = "job-" + char * 32
                self.manager.play(REQUEST["id"], request_id)
                self.finish()
                self.assertEqual(self.manager.get().state, "succeeded")
                self.manager.play(REQUEST["id"], request_id)
            self.assertEqual(run_ids, ["job-" + "c" * 32, "job-" + "d" * 32])
        self.assertEqual(self.llm.call_count, 1)
        self.assertEqual(self.reviewer.call_count, 1)
        self.assertEqual(self.audio.call_count, 1)
        self.manager.audio(REQUEST["id"], "job-" + "e" * 32)
        self.finish()
        self.assertEqual(self.manager.get().state, "audio_ready")
        self.assertEqual(self.audio.call_count, 2)
        self.assertEqual(self.llm.call_count, 1)

    def test_running_playback_rejects_new_requests(self) -> None:
        self.manager.generate(REQUEST, LLM)
        self.finish()
        self.manager.audio(REQUEST["id"], "job-" + "b" * 32)
        self.finish()
        entered, release = threading.Event(), threading.Event()

        def run(*args: Any, **kwargs: Any) -> ExecutionResult:
            entered.set()
            release.wait(timeout=2)
            kwargs["on_event"](ExecutionEvent(kind="job", state="succeeded"))
            return ExecutionResult("succeeded", 0)

        with patch("app.performance.run_job", side_effect=run) as execute:
            try:
                self.manager.play(REQUEST["id"], "job-" + "c" * 32)
                self.assertTrue(entered.wait(timeout=2))
                self.manager.play(REQUEST["id"], "job-" + "c" * 32)
                with self.assertRaises(ValueError):
                    self.manager.play(REQUEST["id"], "job-" + "d" * 32)
                with self.assertRaises(ValueError):
                    self.manager.audio(REQUEST["id"], "job-" + "e" * 32)
            finally:
                release.set()
                self.finish()
            self.assertEqual(execute.call_count, 1)

    def test_missing_action_is_regenerated_without_fallback(self) -> None:
        missing = PLAN | {"lines": [PLAN["lines"][0] | {"action": None}]}
        self.llm.side_effect = [json.dumps(missing), json.dumps(PLAN)]
        self.manager.generate(REQUEST, LLM)
        self.finish()
        self.assertEqual(self.manager.get().state, "ready")
        self.assertEqual(self.llm.call_count, 2)
        self.assertEqual(self.reviewer.call_count, 1)
        self.assertIn("遗漏身体动作", self.llm.call_args.args[1][-1]["content"])
        self.audio.assert_not_called()

    def test_invalid_plan_stops_before_audio(self) -> None:
        missing = PLAN | {"lines": [PLAN["lines"][0] | {"action": None}]}
        self.llm.return_value = json.dumps(missing)
        self.manager.generate(REQUEST, LLM)
        self.finish()
        self.assertEqual(self.manager.get().state, "failed")
        self.assertIn("连续三次", self.manager.get().message)
        self.reviewer.assert_not_called()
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
        self.reviewer.assert_not_called()
        self.audio.assert_not_called()

    def test_review_receives_validated_plan_requirements_and_filtered_capabilities(self) -> None:
        self.manager.generate(REQUEST, LLM)
        self.finish()
        self.assertEqual(self.manager.get().state, "ready")
        settings, messages = self.reviewer.call_args.args
        self.assertEqual(settings, LLM)
        self.assertIn("点评智能体", messages[0]["content"])
        request = json.loads(messages[1]["content"])
        self.assertEqual(request["待点评方案"], PLAN)
        self.assertEqual(request["需求"], PoetrySpec(topic="春晓").model_dump())
        self.assertEqual(request["可用能力"]["actions"], ["指向左前", "默认_body"])
        self.assertIn("体裁规则", request)
        self.assertIn("通过校验与点评", self.manager.get().message)
        self.audio.assert_not_called()

    def test_rejected_plan_is_rewritten_using_review_then_reviewed_again(self) -> None:
        revised = PLAN | {"interpretation": "春晨清新，末句惜花；轻柔舒展地吟诵。"}
        self.llm.side_effect = [json.dumps(PLAN), json.dumps(revised)]
        self.reviewer.side_effect = [json.dumps(REJECTION), json.dumps(APPROVAL)]
        self.manager.generate(REQUEST, LLM)
        self.finish()
        job = self.manager.get()
        self.assertEqual(job.state, "ready")
        self.assertEqual(job.plan.model_dump(), revised)
        feedback = self.llm.call_args.args[1][-1]["content"]
        self.assertIn(REJECTION["summary"], feedback)
        self.assertIn(REJECTION["issues"][0], feedback)
        self.assertIn("完整 JSON", feedback)
        self.assertEqual(self.llm.call_count, 2)
        self.assertEqual(self.reviewer.call_count, 2)
        reviewed = json.loads(self.reviewer.call_args.args[1][1]["content"])
        self.assertEqual(reviewed["待点评方案"], revised)
        self.assertEqual(len(self.reviewer.call_args.args[1]), 2)
        self.assertIn(
            revised["interpretation"], (self.root / "jobs" / job.id / "tts-prompt.txt").read_text()
        )
        self.audio.assert_not_called()

    def test_rewrite_must_pass_structure_before_another_review(self) -> None:
        invalid = PLAN | {"lines": [PLAN["lines"][0] | {"action": None}]}
        self.llm.side_effect = [json.dumps(PLAN), json.dumps(invalid), json.dumps(PLAN)]
        self.reviewer.side_effect = [json.dumps(REJECTION), json.dumps(APPROVAL)]
        self.manager.generate(REQUEST, LLM)
        self.finish()
        self.assertEqual(self.manager.get().state, "ready")
        self.assertEqual(self.llm.call_count, 3)
        self.assertEqual(self.reviewer.call_count, 2)

    def test_repeated_review_rejections_stop_without_publishing_plan(self) -> None:
        self.reviewer.return_value = json.dumps(REJECTION)
        self.manager.generate(REQUEST, LLM)
        self.finish()
        job = self.manager.get()
        self.assertEqual(job.state, "failed")
        self.assertIsNone(job.plan)
        self.assertIn("连续三次", job.message)
        self.assertIn(REJECTION["issues"][0], job.message)
        self.assertEqual(self.llm.call_count, 3)
        self.assertEqual(self.reviewer.call_count, 3)
        self.assertFalse((self.root / "jobs" / job.id / "tts-prompt.txt").exists())
        with self.assertRaisesRegex(ValueError, "前一步"):
            self.manager.audio(job.id, "job-" + "b" * 32)
        self.audio.assert_not_called()

    def test_invalid_review_is_corrected_without_rewriting_valid_plan(self) -> None:
        self.reviewer.side_effect = ["invalid JSON", json.dumps(APPROVAL)]
        self.manager.generate(REQUEST, LLM)
        self.finish()
        self.assertEqual(self.manager.get().state, "ready")
        self.assertEqual(self.llm.call_count, 1)
        self.assertEqual(self.reviewer.call_count, 2)
        self.assertIn("点评输出未通过校验", self.reviewer.call_args.args[1][-1]["content"])

    def test_invalid_review_never_implicitly_approves_or_rewrites_plan(self) -> None:
        invalid_reviews = [
            {},
            APPROVAL | {"approved": "true"},
            APPROVAL | {"approved": 1},
            APPROVAL | {"summary": "   "},
            APPROVAL | {"issues": ["仍需修改"]},
            APPROVAL | {"extra": "unknown"},
            REJECTION | {"issues": []},
            REJECTION | {"issues": ["   "]},
        ]
        for invalid in invalid_reviews:
            with self.subTest(review=invalid):
                self.llm.reset_mock()
                self.reviewer.reset_mock()
                self.reviewer.return_value = json.dumps(invalid)
                with self.assertRaisesRegex(IntegrationError, "点评智能体连续三次返回无效点评"):
                    generate_plan(PoetrySpec(topic="春晓"), INVENTORY, LLM, threading.Event())
                self.assertEqual(self.llm.call_count, 1)
                self.assertEqual(self.reviewer.call_count, 3)

    def test_review_network_failure_does_not_bypass_review_or_trigger_rewrite(self) -> None:
        self.reviewer.side_effect = IntegrationError("API 请求失败")
        self.manager.generate(REQUEST, LLM)
        self.finish()
        self.assertEqual(self.manager.get().state, "failed")
        self.assertIsNone(self.manager.get().plan)
        self.assertIn("API 请求失败", self.manager.get().message)
        self.assertEqual(self.llm.call_count, 1)
        self.assertEqual(self.reviewer.call_count, 1)
        self.audio.assert_not_called()

    def test_cancel_during_review_does_not_publish_or_rewrite_plan(self) -> None:
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def review(*args: Any, **kwargs: Any) -> str:
            entered.set()
            release.wait(timeout=2)
            return json.dumps(REJECTION)

        self.reviewer.side_effect = review
        self.manager.generate(REQUEST, LLM)
        self.assertTrue(entered.wait(timeout=2))
        current = self.manager.get()
        self.assertEqual(current.state, "generating")
        self.assertIsNone(current.plan)
        self.assertIn("点评智能体正在评审", current.message)
        self.manager.cancel(REQUEST["id"])
        release.set()
        self.finish()
        self.assertEqual(self.manager.get().state, "cancelled")
        self.assertIsNone(self.manager.get().plan)
        self.assertEqual(self.llm.call_count, 1)
        self.audio.assert_not_called()

    def test_missing_or_blank_interpretation_is_regenerated(self) -> None:
        for interpretation in (None, "", "   "):
            with self.subTest(interpretation=interpretation):
                missing = dict(PLAN)
                if interpretation is None:
                    missing.pop("interpretation")
                else:
                    missing["interpretation"] = interpretation
                self.llm.reset_mock()
                self.llm.side_effect = [json.dumps(missing), json.dumps(PLAN)]
                poem = generate_plan(PoetrySpec(topic="春晓"), INVENTORY, LLM, threading.Event())
                self.assertEqual(poem.interpretation, PLAN["interpretation"])
                self.assertEqual(self.llm.call_count, 2)
                self.assertIn("interpretation", self.llm.call_args.args[1][-1]["content"])
                self.audio.assert_not_called()

    def test_legacy_plan_without_interpretation_restores_and_renders(self) -> None:
        legacy = dict(PLAN)
        legacy.pop("interpretation")
        job = Performance(
            id=REQUEST["id"],
            spec=PoetrySpec(topic="春晓"),
            state="ready",
            plan=Poem.model_validate(legacy),
        )
        self.manager.store.save(job)
        record = self.root / "jobs" / job.id / "performance.json"
        data = json.loads(record.read_text(encoding="utf-8"))
        data["plan"].pop("interpretation")
        record.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        restored = PerformanceManager(self.root / "jobs", self.config_path, project_root=self.root)
        self.addCleanup(restored.close)
        plan = restored.get().plan
        self.assertEqual(plan.interpretation, "")
        prompt = render_prompt(job.spec, plan)
        self.assertIn(PLAN["lines"][0]["text"], prompt)
        self.assertNotIn("整体情感与意境（", prompt)

    def test_interpretation_counts_toward_tts_prompt_limit(self) -> None:
        spec = PoetrySpec(topic="春晓", voice="声" * 1200, soundscape="")
        poem = Poem.model_validate(
            PLAN
            | {
                "interpretation": "",
                "lines": [PLAN["lines"][0] | {"text": "诗" * 800, "direction": "轻" * 600}],
            }
        )
        prompt = render_prompt(spec, poem)
        self.assertLess(len(prompt), 3000)
        with self.assertRaisesRegex(ValueError, "3000"):
            render_prompt(spec, poem.model_copy(update={"interpretation": "情" * 600}))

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

    def test_planning_uses_only_the_five_allowed_actions(self) -> None:
        inventory = RobotInventory(
            expressions=["微笑"],
            actions=list(PERFORMANCE_ACTIONS) + ["欢迎", "手垂下", "自检", "自我介绍"],
        )
        self.assertEqual(set(performance_capabilities(inventory).actions), PERFORMANCE_ACTIONS)
        self.llm.return_value = json.dumps(
            PLAN | {"lines": [PLAN["lines"][0] | {"action": "默认_body"}]}
        )
        poem = generate_plan(PoetrySpec(topic="春晓"), inventory, LLM, threading.Event())
        self.assertEqual(poem.lines[0].action, "默认_body")
        prompt = render_prompt(PoetrySpec(topic="春晓"), poem)
        self.assertIn("实际朗诵时长至少 3 秒", prompt)
        self.assertNotIn("默认_body", prompt)

    def test_disallowed_action_is_rejected_even_when_robot_supports_it(self) -> None:
        for action in ("欢迎", "手垂下", "自检", "自我介绍", None):
            with self.subTest(action=action):
                self.llm.return_value = json.dumps(
                    PLAN | {"lines": [PLAN["lines"][0] | {"action": action}]}
                )
                with self.assertRaisesRegex(ValueError, "不允许的动作"):
                    generate_plan(PoetrySpec(topic="春晓"), INVENTORY, LLM, threading.Event())

    def test_short_sentence_audio_can_be_prepared_and_played(self) -> None:
        self.prepared.segments[0].end_ms = 3200  # 2.9 seconds of detected narration.
        self.manager.generate(REQUEST, LLM)
        self.finish()
        self.manager.audio(REQUEST["id"], "job-" + "b" * 32)
        self.finish()
        self.assertEqual(self.manager.get().state, "audio_ready")
        self.assertTrue(self.manager.get().audio_ready)
        with patch("app.performance.run_job", return_value=ExecutionResult("succeeded", 0)) as run:
            self.manager.play(REQUEST["id"], "job-" + "c" * 32)
            self.finish()
        run.assert_called_once()
        self.assertEqual(self.manager.get().state, "succeeded")

    def test_target_duration_cannot_override_three_seconds_per_sentence(self) -> None:
        poem = Poem.model_validate(PLAN | {"lines": PLAN["lines"] * 2})
        with self.assertRaisesRegex(ValueError, "不能少于 6 秒"):
            render_prompt(PoetrySpec(topic="春晓", target_seconds=5), poem)

    def test_disabled_expressions_are_filtered_and_rejected_in_new_plans(self) -> None:
        disabled = ["关机", "四处张望", "自我介绍", "自检", "高频眨眼", "休眠"]
        capabilities = performance_capabilities(
            RobotInventory(expressions=["微笑", *disabled], actions=["默认_body"])
        )
        self.assertEqual(capabilities.expressions, ["微笑"])
        for expression in disabled:
            with self.subTest(expression=expression):
                self.llm.return_value = json.dumps(
                    PLAN | {"lines": [PLAN["lines"][0] | {"expression": expression}]}
                )
                with self.assertRaisesRegex(ValueError, "已禁用的表情"):
                    generate_plan(PoetrySpec(topic="春晓"), INVENTORY, LLM, threading.Event())
        self.audio.assert_not_called()


if __name__ == "__main__":
    unittest.main()
