"""Provider switching, credential migration and the Doubao request contract."""

import io
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import _paths  # noqa: F401

from app.settings import SettingsStore, public_config, update_config
from contracts import IntegrationError
from poetry.llm import ModelSettings, call_model


class ModelTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name) / "llm.log"
        log_path = patch("poetry.llm.DIALOGUE_LOG", self.log)
        log_path.start()
        self.addCleanup(log_path.stop)

    def test_switching_keeps_independent_credentials_and_hides_them(self) -> None:
        config = update_config(ModelSettings(), {"api_key": "deepseek-test"})
        config = update_config(config, {"provider": "doubao", "api_key": "doubao-test"})
        config = update_config(config, {"provider": "deepseek", "api_key": ""})
        self.assertEqual(config.connection.api_key, "deepseek-test")
        self.assertEqual(config.doubao.api_key, "doubao-test")
        public = json.dumps(public_config(config))
        self.assertNotIn("deepseek-test", public)
        self.assertNotIn("doubao-test", public)

    def test_doubao_uses_ark_chat_completions_and_selected_key(self) -> None:
        config = update_config(ModelSettings(), {"provider": "doubao", "api_key": "ark-test"})
        reply = {
            "choices": [{"message": {"content": '{"body":"春眠不觉晓"}'}, "finish_reason": "stop"}]
        }
        with patch("poetry.llm.build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(json.dumps(reply).encode())
            self.assertIn("春眠不觉晓", call_model(config, [{"role": "user", "content": "春晓"}]))
            request = opener.return_value.open.call_args.args[0]
        self.assertEqual(
            request.full_url, "https://ark.cn-beijing.volces.com/api/v3/chat/completions"
        )
        self.assertEqual(request.get_header("Authorization"), "Bearer ark-test")
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "doubao-seed-2-1-turbo-260628")
        self.assertEqual(payload["response_format"], {"type": "json_object"})

    def test_dialogue_log_appends_raw_request_and_response_before_validation(self) -> None:
        config = update_config(ModelSettings(), {"api_key": "private-log-test-key"})
        messages = [
            {"role": "system", "content": "你是诗人。\n只输出 JSON。"},
            {"role": "user", "content": "春晓"},
        ]
        reply = json.dumps(
            {
                "choices": [{"message": {"content": "初稿"}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 42},
                "vendor_field": "原样保留",
            },
            ensure_ascii=False,
        ).encode("utf-8")
        with patch("poetry.llm.build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(reply)
            self.assertEqual(call_model(config, messages), "初稿")
            request_body = opener.return_value.open.call_args.args[0].data.decode("utf-8")
            first = self.log.read_text(encoding="utf-8")
            self.assertIn(request_body, first)
            self.assertIn(reply.decode("utf-8"), first)
            messages.extend(
                [
                    {"role": "assistant", "content": "初稿"},
                    {"role": "user", "content": "请重新生成完整 JSON。"},
                ]
            )
            opener.return_value.open.return_value = io.BytesIO(b"invalid response")
            with self.assertRaises(IntegrationError):
                call_model(config, messages)
            second_body = opener.return_value.open.call_args.args[0].data.decode("utf-8")
        log = self.log.read_text(encoding="utf-8")
        self.assertTrue(log.startswith(first))
        self.assertIn(second_body, log)
        self.assertIn("invalid response", log)
        self.assertEqual(log.count(" REQUEST ==="), 2)
        self.assertEqual(log.count(" RESPONSE ==="), 2)
        self.assertNotIn("private-log-test-key", log)
        self.assertNotIn("Authorization", log)

    def test_dialogue_log_keeps_http_error_body(self) -> None:
        config = update_config(ModelSettings(), {"api_key": "test"})
        body = b'{"error":{"message":"rate limited"}}'
        error = HTTPError(
            config.connection.base_url, 429, "Too Many Requests", {}, io.BytesIO(body)
        )
        with patch("poetry.llm.build_opener") as opener:
            opener.return_value.open.side_effect = error
            with self.assertRaises(IntegrationError):
                call_model(config, [{"role": "user", "content": "春晓"}])
        log = self.log.read_text(encoding="utf-8")
        self.assertIn("RESPONSE HTTP 429", log)
        self.assertIn(body.decode("utf-8"), log)

    def test_network_failures_keep_reason_elapsed_and_phase(self) -> None:
        config = update_config(ModelSettings(), {"api_key": "private-network-key"})
        for error in (
            URLError(socket.gaierror(-2, "Name or service not known")),
            URLError(TimeoutError("connection timed out")),
            ConnectionResetError("private-network-key connection reset"),
        ):
            with self.subTest(error=error), patch("poetry.llm.build_opener") as opener:
                opener.return_value.open.side_effect = error
                with patch("poetry.llm.time.monotonic", side_effect=[10.0, 140.0]):
                    with self.assertRaises(IntegrationError) as raised:
                        call_model(config, [{"role": "user", "content": "春晓"}])
                reason = error.reason if isinstance(error, URLError) else error
                self.assertIn(type(reason).__name__, str(raised.exception))
                self.assertIn("130.0 秒", str(raised.exception))
                self.assertIn("连接或等待响应头", str(raised.exception))
                self.assertNotIn(config.connection.api_key, str(raised.exception))
        log = self.log.read_text(encoding="utf-8")
        self.assertEqual(log.count(" ERROR ==="), 3)
        self.assertIn("Name or service not known", log)
        self.assertNotIn(config.connection.api_key, log)

    def test_response_read_timeout_is_identified(self) -> None:
        config = update_config(ModelSettings(), {"api_key": "test"})
        with patch("poetry.llm.build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.read.side_effect = TimeoutError("read timed out")
            with self.assertRaisesRegex(IntegrationError, "读取响应正文.*TimeoutError"):
                call_model(config, [{"role": "user", "content": "春晓"}])

    def test_legacy_settings_migrate_only_model_fields(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = SettingsStore(Path(folder))
            stored = json.dumps(
                {
                    "api_key": "old-test",
                    "model": "deepseek-flash",
                    "base_url": "https://api.deepseek.com",
                    "smtp_password": "removed",
                }
            ).encode()
            with patch("app.settings.dpapi", side_effect=lambda content, **kwargs: content):
                store.path.write_bytes(stored)
                migrated = SettingsStore(Path(folder))
                migrated.save({})
                self.assertEqual(migrated.get().connection.api_key, "old-test")
                self.assertNotIn("smtp", store.path.read_text())


if __name__ == "__main__":
    unittest.main()
