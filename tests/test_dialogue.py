"""Public dialogue, failed drafts, persistence and API response regressions."""

import json
import threading
import unittest
from typing import Any

import _paths  # noqa: F401
import test_performance as performance
from test_performance import (
    APPROVAL,
    INVENTORY,
    LLM,
    PLAN,
    REJECTION,
    REQUEST,
)

from app.performance import PerformanceManager
from poetry.model import PoetrySpec
from poetry.planning import generate_plan


class DialogueTests(unittest.TestCase):
    setUp = performance.PerformanceTests.setUp
    finish = performance.PerformanceTests.finish

    def test_failed_draft_is_retained_with_only_interpretation(self) -> None:
        invalid = PLAN | {
            "title": "PRIVATE_TITLE",
            "lines": [PLAN["lines"][0] | {"direction": "PRIVATE_DIRECTION", "action": None}],
        }
        self.llm.side_effect = [json.dumps(invalid), json.dumps(PLAN)]
        self.manager.generate(REQUEST, LLM)
        self.finish()
        entries = self.manager.get().dialogue
        self.assertEqual(
            [(entry.actor, entry.attempt, entry.status) for entry in entries],
            [
                ("generator", 1, "complete"),
                ("validator", 1, "rejected"),
                ("generator", 2, "complete"),
                ("validator", 2, "passed"),
                ("reviewer", 2, "passed"),
            ],
        )
        self.assertEqual(entries[0].content, PLAN["interpretation"])
        self.assertIn("遗漏身体动作", entries[1].issues[0])
        public = json.dumps([entry.model_dump() for entry in entries], ensure_ascii=False)
        self.assertNotIn("PRIVATE_TITLE", public)
        self.assertNotIn("PRIVATE_DIRECTION", public)
        self.assertNotIn("你是诗词编辑", public)

    def test_schema_failure_does_not_expose_raw_output(self) -> None:
        invalid = PLAN | {"lines": [{"text": "PRIVATE_POEM_TEXT", "action": "默认_body"}]}
        self.llm.side_effect = [json.dumps(invalid), json.dumps(PLAN)]
        self.manager.generate(REQUEST, LLM)
        self.finish()
        entries = self.manager.get().dialogue
        self.assertEqual(entries[0].content, PLAN["interpretation"])
        self.assertEqual(entries[1].status, "rejected")
        self.assertIn("lines.0", entries[1].issues[0])
        self.assertNotIn(
            "PRIVATE_POEM_TEXT", self.manager.get().model_dump_json(include={"dialogue"})
        )
        self.assertNotIn("input_value", entries[1].issues[0])

    def test_invalid_json_still_has_a_failed_record(self) -> None:
        self.llm.side_effect = ['{"private": "UNPARSEABLE_OUTPUT"', json.dumps(PLAN)]
        self.manager.generate(REQUEST, LLM)
        self.finish()
        entries = self.manager.get().dialogue
        self.assertEqual(entries[0].actor, "generator")
        self.assertEqual(entries[0].content, "")
        self.assertEqual(entries[1].status, "rejected")
        self.assertIn("JSON", entries[1].issues[0])
        self.assertNotIn(
            "UNPARSEABLE_OUTPUT", self.manager.get().model_dump_json(include={"dialogue"})
        )

    def test_review_rejections_and_invalid_reviews_are_preserved_after_restart(self) -> None:
        self.reviewer.side_effect = [json.dumps(REJECTION), "not json", json.dumps(APPROVAL)]
        self.manager.generate(REQUEST, LLM)
        self.finish()
        entries = self.manager.get().dialogue
        reviews = [entry for entry in entries if entry.actor == "reviewer"]
        self.assertEqual([entry.status for entry in reviews], ["rejected", "invalid", "passed"])
        self.assertEqual(reviews[0].issues, REJECTION["issues"])
        self.assertEqual([entry.attempt for entry in reviews], [1, 2, 2])
        restored = PerformanceManager(self.root / "jobs", self.config_path, project_root=self.root)
        self.addCleanup(restored.close)
        self.assertEqual(restored.get().dialogue, entries)

    def test_exhausted_validation_keeps_all_three_versions(self) -> None:
        self.llm.return_value = json.dumps(PLAN | {"interpretation": ""})
        self.manager.generate(REQUEST, LLM)
        self.finish()
        job = self.manager.get()
        self.assertEqual(job.state, "failed")
        self.assertEqual(len(job.dialogue), 6)
        self.assertEqual([entry.attempt for entry in job.dialogue], [1, 1, 2, 2, 3, 3])
        self.assertTrue(all(entry.status == "rejected" for entry in job.dialogue[1::2]))

    def test_records_are_available_while_review_is_pending(self) -> None:
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def review(*args: Any, **kwargs: Any) -> str:
            entered.set()
            release.wait(timeout=2)
            return json.dumps(APPROVAL)

        self.reviewer.side_effect = review
        self.manager.generate(REQUEST, LLM)
        self.assertTrue(entered.wait(timeout=2))
        current = self.manager.get()
        self.assertEqual(current.state, "generating")
        self.assertEqual([entry.actor for entry in current.dialogue], ["generator", "validator"])
        self.assertIsNone(current.plan)
        release.set()
        self.finish()

    def test_public_dialogue_callback_is_optional_and_receives_safe_entries(self) -> None:
        entries = []
        generate_plan(
            PoetrySpec(topic="春晓"),
            INVENTORY,
            LLM,
            threading.Event(),
            on_dialogue=entries.append,
        )
        self.assertEqual([entry.actor for entry in entries], ["generator", "validator", "reviewer"])
