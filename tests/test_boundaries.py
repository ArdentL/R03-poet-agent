"""Enforce module dependency direction, checkout entries and HTTP compatibility."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from functools import partial
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import _paths  # noqa: F401

from app.performance import Performance, PerformanceManager, StageRequest
from app.server import PoetryHandler
from app.settings import SettingsStore
from poetry.dialogue import DialogueEntry
from poetry.model import PoetrySpec

ROOT = Path(__file__).resolve().parent.parent


class ModuleBoundaryTests(unittest.TestCase):
    def test_feature_modules_do_not_depend_on_each_other_or_app(self) -> None:
        modules = {"app", "poetry", "audio", "robot", "contracts"}
        for package in modules - {"app"}:
            for source in (ROOT / "src" / package).rglob("*.py"):
                tree = ast.parse(source.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    imports = []
                    if isinstance(node, ast.Import):
                        imports = [alias.name for alias in node.names]
                    elif isinstance(node, ast.ImportFrom) and node.level == 0:
                        imports = [node.module or ""]
                    for name in imports:
                        target = name.split(".")[0]
                        with self.subTest(source=source, target=target):
                            self.assertFalse(target in modules - {package, "contracts"})

    def test_application_entry_points_load(self) -> None:
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
        for module in ("app.bootstrap", "app.cli"):
            with self.subTest(module=module):
                result = subprocess.run(
                    [sys.executable, "-m", module, "--help"],
                    cwd=ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("--", result.stdout)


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

    def test_dialogue_api_preserves_rejected_drafts_after_restart(self) -> None:
        job = Performance(
            id="job-" + "e" * 32,
            spec=PoetrySpec(topic="春晓"),
            state="failed",
            dialogue=[
                DialogueEntry(actor="generator", attempt=1, content="清新舒展。"),
                DialogueEntry(
                    actor="validator",
                    attempt=1,
                    status="rejected",
                    content="方案未通过校验。",
                    issues=["缺少身体动作。"],
                ),
            ],
        )
        self.manager.store.save(job)
        restored = PerformanceManager(
            self.root / "jobs", self.root / "robot.json", project_root=self.root
        )
        self.addCleanup(restored.close)
        self.manager.current = restored.get()
        status, raw = self.request(
            "/api/performances", headers={"Cookie": "poetry_token=test-session"}
        )
        self.assertEqual(status, 200)
        data = json.loads(raw)["performance"]
        self.assertEqual(data["dialogue"], [entry.model_dump() for entry in job.dialogue])
        self.assertNotIn("system", raw.decode())

    def test_settings_api_retains_token_checks_and_does_not_expose_keys(self) -> None:
        body = json.dumps({"api_key": "test-private-key"}).encode()
        headers = {"Content-Type": "application/json", "Cookie": "poetry_token=test-session"}
        self.assertEqual(
            self.request("/api/settings", method="POST", body=body, headers=headers)[0], 403
        )
        headers["X-Poetry-Token"] = "test-session"
        status, data = self.request("/api/settings", method="POST", body=body, headers=headers)
        self.assertEqual(status, 200)
        self.assertNotIn(b"test-private-key", data)
        self.assertTrue(json.loads(data)["config"]["api_ready"])

    def test_audio_route_uses_selected_attempt_after_restart(self) -> None:
        job_id, attempt_id = "job-" + "a" * 32, "job-" + "b" * 32
        job = Performance(
            id=job_id,
            spec=PoetrySpec(topic="春晓"),
            state="audio_ready",
            audio_ready=True,
            audio_attempt=StageRequest(id=attempt_id),
        )
        self.manager.store.save(job)
        files = self.manager.store.create_attempt(job_id, attempt_id)
        self.manager.store.save_audio(files, b"saved-audio")
        restored = PerformanceManager(
            self.root / "jobs", self.root / "robot.json", project_root=self.root
        )
        self.manager.current = restored.get()
        status, data = self.request(
            f"/api/performances/{job_id}/audio", headers={"Cookie": "poetry_token=test-session"}
        )
        self.assertEqual((status, data), (200, b"saved-audio"))

    def test_restart_marks_incomplete_execution_unknown_without_launching_work(self) -> None:
        job = Performance(
            id="job-" + "a" * 32,
            spec=PoetrySpec(topic="春晓"),
            state="playing",
            controls_possible=True,
        )
        self.manager.store.save(job)
        restored = PerformanceManager(
            self.root / "jobs", self.root / "robot.json", project_root=self.root
        )
        self.assertEqual(restored.get().state, "unknown")
        self.assertIsNone(restored.worker)
        self.assertEqual(restored.store.load(job.id)["state"], "unknown")


if __name__ == "__main__":
    unittest.main()
