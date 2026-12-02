"""Web access checks and recovery after interrupted robot execution."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from functools import partial
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import _paths  # noqa: F401
from test_performance import PLAN, PLANS

from app.performance import Performance, PerformanceManager
from app.server import PoetryHandler
from app.settings import SettingsStore
from contracts.wire import write_json
from poetry.model import Poem, PoetrySpec


class WebBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.manager = PerformanceManager(
            self.root / "jobs", self.root / "robot.json", project_root=self.root
        )
        self.addCleanup(self.manager.close)
        self.store = SettingsStore(self.root / "settings")
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(
                PoetryHandler, store=self.store, token="test-session", performances=self.manager
            ),
        )
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def request(
        self,
        path: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes]:
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def test_static_files_and_session_protected_api_still_work(self) -> None:
        for path in ("/", "/static/app.js", "/static/poetry.js", "/static/style.css"):
            status, content = self.request(path)
            self.assertEqual(status, 200, path)
            self.assertTrue(content)
        self.assertEqual(self.request("/api/performances")[0], 403)
        status, data = self.request(
            "/api/performances", headers={"Cookie": "poetry_token=test-session"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), {"performance": None})
        self.assertEqual(self.request("/", headers={"Host": "untrusted.example"})[0], 403)
        job = Performance(
            id="job-" + "b" * 32,
            spec=PoetrySpec(topic="春晓"),
            state="ready",
            plans=[Poem.model_validate(p) for p in PLANS],
        )
        self.manager.current = job
        self.manager.store.save(job)
        headers = {
            "Content-Type": "application/json",
            "Cookie": "poetry_token=test-session",
            "X-Poetry-Token": "test-session",
        }
        path = f"/api/performances/{job.id}/select"
        self.assertEqual(
            self.request(path, method="POST", body=b'{"plan_index": 3}', headers=headers)[0], 400
        )
        status, raw = self.request(path, method="POST", body=b'{"plan_index": 2}', headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["performance"]["plan"], PLANS[2])
        restored = PerformanceManager(
            self.root / "jobs", self.root / "robot.json", project_root=self.root
        )
        self.assertEqual(restored.get().selected_plan, 2)

    def test_restart_marks_incomplete_execution_unknown_without_launching_work(self) -> None:
        legacy = {
            "version": 3,
            "id": "job-" + "a" * 32,
            "spec": PoetrySpec(topic="春晓").model_dump(),
            "state": "playing",
            "controls_possible": True,
            "plan": PLAN,
            "dialogue": [
                {"actor": "reviewer", "attempt": 1, "status": "passed", "content": "旧点评"}
            ],
        }
        write_json(self.root / "jobs" / legacy["id"] / "performance.json", legacy)
        restored = PerformanceManager(
            self.root / "jobs", self.root / "robot.json", project_root=self.root
        )
        self.assertEqual(restored.get().state, "unknown")
        self.assertIsNone(restored.worker)
        self.assertEqual(restored.get().selected_plan, 0)
        self.assertEqual(restored.get().plan.model_dump(), PLAN)
        self.assertEqual(restored.get().dialogue, [])
        self.assertEqual(restored.store.load(legacy["id"])["version"], 4)


if __name__ == "__main__":
    unittest.main()
