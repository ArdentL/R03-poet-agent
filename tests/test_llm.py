"""Provider switching preserves credentials without exposing them."""

import json
import unittest

import _paths  # noqa: F401

from app.settings import public_config, update_config
from poetry.llm import ModelSettings


class ModelTests(unittest.TestCase):
    def test_switching_keeps_independent_credentials_and_hides_them(self) -> None:
        config = update_config(ModelSettings(), {"api_key": "deepseek-test"})
        config = update_config(config, {"provider": "doubao", "api_key": "doubao-test"})
        config = update_config(config, {"provider": "deepseek", "api_key": ""})
        self.assertEqual(config.connection.api_key, "deepseek-test")
        self.assertEqual(config.doubao.api_key, "doubao-test")
        public = json.dumps(public_config(config))
        self.assertNotIn("deepseek-test", public)
        self.assertNotIn("doubao-test", public)


if __name__ == "__main__":
    unittest.main()
