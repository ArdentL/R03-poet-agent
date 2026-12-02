"""Batch validation retries and persisted candidate selection."""

import json
import unittest

import _paths  # noqa: F401
import test_performance as performance
from test_performance import BATCH, LLM, PLAN, PLANS, REQUEST

from app.performance import PerformanceManager


class PlanningTests(unittest.TestCase):
    setUp = performance.PerformanceTests.setUp
    finish = performance.PerformanceTests.finish

    def test_invalid_batch_retries_then_persists_three_options_without_selecting(self) -> None:
        for invalid in (
            {"plans": PLANS[:2]},
            {"plans": [PLAN] * 3},
            {"plans": PLANS[:2] + [PLAN | {"lines": [PLAN["lines"][0] | {"action": None}]}]},
        ):
            with self.subTest(invalid=invalid):
                self.llm.reset_mock()
                self.llm.side_effect = [json.dumps(invalid), json.dumps(BATCH)]
                request = REQUEST | {"id": "job-" + str(len(self.manager.store.records()) + 1) * 32}
                self.manager.generate(request, LLM)
                self.finish()
                job = self.manager.get()
                self.assertEqual(job.state, "ready")
                self.assertIsNone(job.plan)
                self.assertEqual(self.llm.call_count, 2)
                self.assertEqual(
                    [e.candidate for e in job.dialogue if e.actor == "generator"], [1, 2, 3]
                )
                self.assertEqual(job.dialogue[0].status, "rejected")
                restored = PerformanceManager(
                    self.root / "jobs", self.config_path, project_root=self.root
                )
                self.assertEqual(restored.get(), job)
        self.audio.assert_not_called()


if __name__ == "__main__":
    unittest.main()
