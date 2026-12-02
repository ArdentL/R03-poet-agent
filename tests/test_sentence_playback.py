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
    Cancelled,
    Control,
    OutcomeUnknown,
    RosDriver,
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
        self.player_start = self.player_end = self.runner = self.audio_runner = None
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
        session = strings[0].replace("/expression/", "/dialogue/").replace("/action/", "/dialogue/")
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
        self.history.append((channel + "_submit", session, self.now))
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
                0.001,
                lambda: self.finish_channel(
                    "audio_start",
                    session,
                    lambda: self.on_player(SimpleNamespace(dialogue_id=session, status=1)),
                ),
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

    def test_audio_advances_on_its_end_while_cues_wait_in_all_end_orders(self) -> None:
        for order in itertools.permutations(("audio", "expression", "action")):
            with self.subTest(order=order):
                driver = FakeDriver(dict(zip(order, (0.6, 0.8, 1.0), strict=True)))
                self.run_driver(driver)
                submissions = [e for e in driver.history if e[0] == "submit"]
                self.assertEqual(len(submissions), 2)
                first = {e[0]: e[2] for e in driver.history if e[1] == submissions[0][1]}
                second = {e[0]: e[2] for e in driver.history if e[1] == submissions[1][1]}
                self.assertGreaterEqual(second["submit"], first["audio"])
                self.assertLessEqual(second["submit"] - first["audio"], 0.02)
                for channel in ("expression", "action"):
                    self.assertGreaterEqual(
                        second[channel + "_submit"],
                        max(first["expression"], first["action"], second["audio_start"]),
                    )
                self.assertGreaterEqual(driver.now, max(second.values()))
                self.assertEqual(bytes(driver.pcm), self.pcm)
                actions = [c for c in driver.calls if c[0] == "servo_action"]
                self.assertEqual([c[1][1] for c in actions], ["默认_body", "指向右前"])
                self.assertTrue(all(c[2] == (1,) for c in actions))
                self.assertTrue(all(c[1][6] == "" for c in driver.calls if c[0] == "head_command"))
                self.assertIsNone(driver.active_session)
                self.assertIsNone(driver.active_action)

    def test_missing_cue_end_does_not_block_audio_but_times_out_without_next_cues(self) -> None:
        for missing in ("expression", "action", "audio"):
            with self.subTest(missing=missing):
                driver = FakeDriver({"audio": 0.4, "expression": 0.6, "action": 0.8}, missing)
                with self.assertRaises(OutcomeUnknown):
                    self.run_driver(driver)
                self.assertEqual(
                    sum(e[0] == "submit" for e in driver.history), 1 if missing == "audio" else 2
                )
                self.assertEqual(sum(c[0] == "head_command" for c in driver.calls), 1)

    def test_cue_backlog_preserves_every_sentence_after_all_audio_ends(self) -> None:
        self.job["segments"] = [
            self.job["segments"][0]
            | {"id": f"sentence-{i + 1:04d}", "start_ms": i * 200, "end_ms": i * 200 + 150}
            for i in range(4)
        ]
        driver = FakeDriver({"audio": 0.1, "expression": 0.7, "action": 0.9})
        driver.options["action_timeout"] = 1.0
        self.run_driver(driver)
        sessions = [e[1] for e in driver.history if e[0] == "submit"]
        self.assertEqual(len(sessions), 4)
        events = [{e[0]: e[2] for e in driver.history if e[1] == s} for s in sessions]
        self.assertLess(events[-1]["audio"], events[0]["action"])
        for previous, current in zip(events, events[1:]):
            for channel in ("expression", "action"):
                self.assertGreaterEqual(
                    current[channel + "_submit"], max(previous["expression"], previous["action"])
                )
        self.assertGreaterEqual(driver.now, events[-1]["action"])
        self.assertEqual(bytes(driver.pcm), self.pcm)

    def test_cancel_during_final_drain_does_not_dispatch_queued_cues(self) -> None:
        driver = FakeDriver({"audio": 0.1, "expression": 0.9, "action": 1.0})
        driver.later(0.7, lambda: driver.control.cancel("test cancellation"))
        with self.assertRaises(Cancelled):
            self.run_driver(driver)
        self.assertEqual(sum(e[0] == "audio" for e in driver.history), 2)
        self.assertEqual(sum(c[0] == "head_command" for c in driver.calls), 1)


if __name__ == "__main__":
    unittest.main()
