"""Kilo lanes take the current account token from the login Keychain."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from xcheck import adapters, models


class KiloKeyTests(unittest.TestCase):
    def test_keychain_token_replaces_a_stale_inherited_environment(self):
        with patch.dict(os.environ, {"KILO_API_KEY": "stale-from-old-pane"}), \
                patch.object(models, "_keychain_kilo_key", return_value="renewed"):
            self.assertEqual(models.kilo_key(), "renewed")

    def test_environment_is_the_fallback_without_a_keychain_item(self):
        with patch.dict(os.environ, {"KILO_API_KEY": " exported "}), \
                patch.object(models, "_keychain_kilo_key", return_value=None):
            self.assertEqual(models.kilo_key(), "exported")
        with patch.dict(os.environ, {}, clear=False), patch.object(models, "_keychain_kilo_key", return_value=None):
            os.environ.pop("KILO_API_KEY", None)
            self.assertIsNone(models.kilo_key())

    def test_lane_environment_carries_the_keychain_token(self):
        peer = adapters.parse_lane("opencode:kilo/vendor/model:free")
        offer = {"data": [{"id": "vendor/model:free", "name": "Example", "isFree": True,
                           "pricing": {"prompt": "0", "completion": "0", "request": "0"},
                           "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
                           "supported_parameters": ["tools"], "context_length": 100000,
                           "top_provider": {"max_completion_tokens": 10000}}]}
        with patch.dict(os.environ, {"KILO_API_KEY": "stale-from-old-pane"}), \
                patch.object(models, "_keychain_kilo_key", return_value="renewed"), \
                patch.object(models, "fetch", return_value=offer):
            env = adapters._opencode_env(peer)
        self.assertEqual(env["KILO_API_KEY"], "renewed")


if __name__ == "__main__":
    unittest.main()
