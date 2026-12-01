"""Actual executor sequencing with a simulated clock and robot events; no ROS or motion."""

from __future__ import annotations

import itertools
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import _paths  # noqa: F401

from robot.runtime.remote import (
    Control,
    OutcomeUnknown,
    RosDriver,
    SentenceRunner,
    sentence_ranges,
)


class FakeDriver(RosDriver):
    def __init__(self, delays: dict[str, float], missing: str = "") -> None:
        self.options = {
            "expression_offset_ms": 0,
            "action_offset_ms": 0,
            "service_timeout": 1,
            "action_timeout": 2,
            "start_timeout": 1,
            "end_timeout": 2,
        }
        self.control = Control()
        self.Dialogue = SimpleNamespace(FREME_START=1, FREME_PROCESSING=2, FREME_END=3)
        self.active_action = self.active_session = self.current_expression = None
        self.player_start = self.player_end = self.runner = None
        self.frame_index = 0
        self.monitoring = False
        self.now = 0.0
        self.events: list[tuple[float, Any]] = []
        self.calls: list[tuple[str, tuple[str, ...], tuple[int, ...]]] = []
        self.history: list[tuple[str, str, float]] = []
        self.pcm = bytearray()
        self.delays = {"audio": 0.4, "expression": 0.6, "action": 0.8} | delays
        self.missing = missing

    def later(self, delay: float, callback: Any) -> None:
        self.events.append((self.now + delay, callback))

    def tick(self, seconds: float = 0.01) -> None:
        self.control.check()
        self.now += max(seconds, 0.001)
        ready = sorted((item for item in self.events if item[0] <= self.now), key=lambda x: x[0])
        self.events = [item for item in self.events if item[0] > self.now]
        for _, callback in ready:
            callback()

    def finish_channel(self, channel: str, session: str, callback: Any) -> None:
        self.history.append((channel, session, self.now))
        callback()

    def begin_call(
        self, command: str, strings: tuple[str, ...] = (), ints: tuple[int, ...] = ()
    ) -> Any:
        self.calls.append((command, strings, ints))
        session = self.active_session
        if command == "head_command":
            channel = "expression"
            start = SimpleNamespace(
                msg_type="expression_status", expr_expression=strings[1], expr_status=1
            )
            end = SimpleNamespace(
                msg_type="expression_status", expr_expression=strings[1], expr_status=4
            )
        else:
            channel = "action"
            start = SimpleNamespace(msg_type="servo_status", action_id=strings[0], status=1)
            end = SimpleNamespace(msg_type="servo_status", action_id=strings[0], status=4)
        self.later(0.001, lambda: self.on_event(start))
        if self.missing != channel:
            self.later(
                self.delays[channel],
                lambda: self.finish_channel(channel, session, lambda: self.on_event(end)),
            )
        response = SimpleNamespace(success=True)
        return SimpleNamespace(done=lambda: True, result=lambda: response)

    def send(self, state: int, data: bytes = b"", check: bool = True) -> None:
        session = self.active_session
        if state == self.Dialogue.FREME_START:
            self.history.append(("submit", session, self.now))
            self.later(
                0.001, lambda: self.on_player(SimpleNamespace(dialogue_id=session, status=1))
            )
        elif state == self.Dialogue.FREME_PROCESSING:
            self.pcm.extend(data)
        elif state == self.Dialogue.FREME_END:
            if self.missing != "audio":
                self.later(
                    self.delays["audio"],
                    lambda: self.finish_channel(
                        "audio",
                        session,
                        lambda: self.on_player(SimpleNamespace(dialogue_id=session, status=2)),
                    ),
                )
        else:
            raise AssertionError(f"Unexpected control state {state}")


class SentencePlaybackTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.pcm = bytes(range(256)) * 150  # 19200 PCM frames, including all gaps.
        with wave.open(str(self.root / "audio.wav"), "wb") as output:
            output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            output.writeframes(self.pcm)
        self.job = {
            "job_id": "job-test",
            "audio": {"frames": len(self.pcm) // 2},
            "segments": [
                {
                    "id": "sentence-0001",
                    "start_ms": 20,
                    "end_ms": 300,
                    "expression": "微笑",
                    "action": "默认_body",
                },
                {
                    "id": "sentence-0002",
                    "start_ms": 450,
                    "end_ms": 750,
                    "expression": "微笑",
                    "action": "指向右前",
                },
            ],
        }

    def run_driver(self, driver: FakeDriver) -> None:
        self.job["playback"] = driver.options
        with (
            patch("robot.runtime.remote.time.monotonic", side_effect=lambda: driver.now),
            patch("robot.runtime.remote.emit"),
        ):
            driver.play_sequence(self.job, self.root)

    def test_next_sentence_waits_for_all_three_end_orders_without_stop(self) -> None:
        for order in itertools.permutations(("audio", "expression", "action")):
            with self.subTest(order=order):
                driver = FakeDriver(dict(zip(order, (0.6, 0.8, 1.0), strict=True)))
                self.run_driver(driver)
                submissions = [e for e in driver.history if e[0] == "submit"]
                self.assertEqual(len(submissions), 2)
                first_end = [
                    e[2] for e in driver.history if e[1] == submissions[0][1] and e[0] != "submit"
                ]
                self.assertEqual(len(first_end), 3)
                self.assertGreaterEqual(submissions[1][2], max(first_end))
                self.assertEqual(bytes(driver.pcm), self.pcm)
                actions = [c for c in driver.calls if c[0] == "servo_action"]
                self.assertEqual([c[1][1] for c in actions], ["默认_body", "指向右前"])
                self.assertTrue(all(c[2] == (1,) for c in actions))
                self.assertTrue(all(c[1][6] == "" for c in driver.calls if c[0] == "head_command"))
                self.assertIsNone(driver.active_session)
                self.assertIsNone(driver.active_action)

    def test_missing_expression_or_action_end_never_advances(self) -> None:
        for missing in ("expression", "action", "audio"):
            with self.subTest(missing=missing):
                driver = FakeDriver({"audio": 0.4, "expression": 0.6, "action": 0.8}, missing)
                with self.assertRaises(OutcomeUnknown):
                    self.run_driver(driver)
                self.assertEqual(sum(e[0] == "submit" for e in driver.history), 1)

    def test_only_matching_started_events_complete_a_sentence(self) -> None:
        driver = FakeDriver({})
        self.job["playback"] = driver.options
        runner = SentenceRunner(driver, self.job, self.job["segments"][0])
        driver.player_start = 0.0
        with patch("robot.runtime.remote.emit"):
            runner.pump()
            runner.on_expression("微笑", 4)
            self.assertFalse(runner.expression_ended)
            runner.on_expression("伤心", 1)
            self.assertFalse(runner.expression_started)
            runner.on_action("old/action", 4)
            self.assertFalse(runner.action_ended)
            with self.assertRaises(OutcomeUnknown):
                runner.on_action(runner.action_id, 4)

    def test_sentence_ranges_partition_silence_and_speech_without_loss(self) -> None:
        ranges = sentence_ranges(self.job)
        self.assertEqual([(start, end) for _, start, end in ranges], [(0, 9000), (9000, 19200)])

    def test_stale_player_end_cannot_finish_current_sentence(self) -> None:
        driver = FakeDriver({})
        driver.active_session = "new"
        driver.player_start = 1.0
        driver.on_player(SimpleNamespace(dialogue_id="old", status=2))
        self.assertIsNone(driver.player_end)


if __name__ == "__main__":
    unittest.main()
