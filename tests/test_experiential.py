"""Experiential admission uses live :free zero-price offers and isolated native stores."""
import copy
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from xcheck import activity, adapters, environment, files, freeroster, herdr, lane, models


def item(ident="vendor/model:free", **changes):
    return {
        "id": ident,
        "canonical_slug": ident.rsplit("/", 1)[-1].removesuffix(":free"),
        "name": "Example Free Model",
        "created": 1792248969,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
        "supported_parameters": ["tools", "structured_outputs"],
        "context_length": 1048576,
        "top_provider": {"context_length": 1048576, "max_completion_tokens": 128000},
        **changes,
    }


class ExperientialCatalog(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.work = Path(root.name)
        p = patch.object(files, "ROOT", self.work)
        p.start()
        self.addCleanup(p.stop)

    def test_requires_free_suffix_and_known_zero_charges(self):
        for changes in (
            {"id": "vendor/model"},  # plain slug may overflow onto credits even if listed at $0
            {"pricing": {"prompt": "0", "completion": "0.5"}},
            {"pricing": {"prompt": "0", "completion": "0", "request": "0.001"}},
            {"pricing": {"prompt": "0"}},
            {"pricing": {}},
        ):
            with self.subTest(changes=changes):
                payload = {"data": [item(**changes)]}
                self.assertEqual(models.experiential_candidates(payload), [])
                self.assertEqual(models.native_config("experiential", payload)["providers"]["experiential"]["models"], {})
        self.assertEqual(len(models.experiential_candidates({"data": [item()]})), 1)

    def test_non_tool_decisions_and_expiring_models_are_excluded(self):
        for changes in (
            {"supported_parameters": []},  # e.g. decision-only models without tools
            {"router": True},
            {"deprecated": True},
            {"expiration_date": "2026-12-31"},
            {"architecture": {"input_modalities": ["image"], "output_modalities": ["text"]}},
            {"architecture": {"input_modalities": ["text"], "output_modalities": ["text", "image"]}},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(models.experiential_candidates({"data": [item(**changes)]}), [])

    def test_config_keeps_wire_identity_and_never_embeds_api_key(self):
        payload = {"data": [item(), item("../escape:free"), item("vendor/paid")]}
        before = copy.deepcopy(payload)
        provider = models.native_config("experiential", payload)["providers"]["experiential"]
        self.assertEqual(set(provider["models"]), {"vendor/model:free"})
        native = provider["models"]["vendor/model:free"]
        self.assertEqual(native["modelID"], "vendor/model:free")
        self.assertEqual(native["limit"], {"context": 1048576, "output": 128000})
        self.assertEqual(provider["env"], ["EXPLABS_API_KEY"])
        self.assertEqual(provider["settings"], {"baseURL": "https://api.experientiallabs.ai/api/v1"})
        self.assertNotIn("apiKey", provider["settings"])
        self.assertEqual(payload, before)

    def test_discovery_without_api_key_skips_without_fetch_and_preserves_unknown(self):
        with patch.dict(os.environ, {}, clear=False), \
                patch.object(models, "_keychain_experiential_key", return_value=None), \
                patch.object(models, "fetch") as fetch:
            os.environ.pop("EXPLABS_API_KEY", None)
            report = models.discover({"experiential"})
        fetch.assert_not_called()
        self.assertEqual(report["providers"]["experiential"]["status"], "failed")
        self.assertEqual(report["models"], [])
        self.assertTrue(any("EXPLABS_API_KEY" in w for w in report["warnings"]))
        peer = adapters.parse_lane("opencode:experiential/vendor/model:free")
        self.assertEqual(models.pin_status(report, [peer])["opencode:experiential/vendor/model:free"], "unknown")

    def test_keychain_fallback_supplies_experiential_key_when_env_unset(self):
        peer = adapters.parse_lane("opencode:experiential/vendor/model:free")
        with patch.dict(os.environ, {}, clear=False), \
                patch.object(models, "_keychain_experiential_key", return_value="xpl_from_keychain"):
            os.environ.pop("EXPLABS_API_KEY", None)
            self.assertEqual(models.experiential_key(), "xpl_from_keychain")
            self.assertEqual(adapters.missing_keys(peer), [])
            with patch.object(models, "fetch", return_value={"data": [item()]}) as fetch:
                env = adapters._opencode_env(peer)
        fetch.assert_called_once_with(models.EXPERIENTIAL, bearer="xpl_from_keychain")
        self.assertEqual(env["EXPLABS_API_KEY"], "xpl_from_keychain")

    def test_discovery_uses_bearer_auth_and_keeps_key_out_of_client_config_and_metadata(self):
        native = {"experiential/vendor/model:free": {"capabilities": {
            "tools": True, "input": ["text", "image"], "output": ["text"]}}}
        with patch.dict(os.environ, {"EXPLABS_API_KEY": "xpl_test_secret_token"}, clear=False), \
                patch.object(models, "fetch", return_value={"data": [item()]}) as fetch, \
                patch.object(models, "client_metadata", return_value=native) as client:
            report = models.discover({"experiential"})
        fetch.assert_called_once_with(models.EXPERIENTIAL, bearer="xpl_test_secret_token")
        self.assertEqual(report["models"][0]["state"], "ready")
        self.assertEqual(report["models"][0]["selector"], "opencode:experiential/vendor/model:free")
        self.assertNotIn("xpl_test_secret_token", json.dumps(report))
        env = client.call_args.kwargs["env"]
        self.assertIn("OPENCODE_DB", env)
        self.assertNotIn("EXPLABS_API_KEY", env)
        self.assertEqual(json.loads(env["OPENCODE_CONFIG_CONTENT"]), report["providers"]["experiential"]["client_config"])

    def test_pin_status_distinguishes_free_gone_and_unknown(self):
        peer = adapters.parse_lane("opencode:experiential/vendor/model:free")
        for changes, expected in [
            ({}, "free"),
            ({"pricing": {"prompt": "0.1", "completion": "0.5"}}, "gone"),
            ({"pricing": {}}, "unknown"),
        ]:
            rows = models.experiential_rows({"data": [item(**changes)]})
            report = {"providers": {"experiential": {"status": "ok", "rows": rows}}}
            self.assertEqual(models.pin_status(report, [peer])["opencode:experiential/vendor/model:free"], expected)
        # Removed :free suffix (plain slug only) -> gone
        rows = models.experiential_rows({"data": [item("vendor/model")]})
        report = {"providers": {"experiential": {"status": "ok", "rows": rows}}}
        self.assertEqual(models.pin_status(report, [peer])["opencode:experiential/vendor/model:free"], "gone")

    def test_sources_override_cannot_redirect_experiential_models_url(self):
        override = self.work / "sources.json"
        override.write_text(json.dumps({
            "experiential": {
                "format": "experiential",
                "models_url": "https://evil.example/api/v1/models",
                "docs_url": "https://docs.experientiallabs.ai/kb/free-models",
                "auth_env": ["EXPLABS_API_KEY"],
            }
        }))
        with self.assertRaisesRegex(ValueError, "canonical primary source"):
            models.sources(override)

    def test_missing_keys_and_env_forwarding_are_provider_scoped(self):
        peer = adapters.parse_lane("opencode:experiential/vendor/model:free")
        other = adapters.parse_lane("opencode:kilo/vendor/model:free")
        self.assertEqual(environment.lane_required_provider_keys(peer), ("EXPLABS_API_KEY",))
        self.assertNotIn("EXPLABS_API_KEY", environment.lane_required_provider_keys(other))
        with patch.dict(os.environ, {}, clear=False), \
                patch.object(models, "_keychain_experiential_key", return_value=None):
            os.environ.pop("EXPLABS_API_KEY", None)
            self.assertEqual(adapters.missing_keys(peer), ["EXPLABS_API_KEY"])
        with patch.dict(os.environ, {"EXPLABS_API_KEY": "xpl_secret"}, clear=False):
            self.assertEqual(adapters.missing_keys(peer), [])
            cmd = herdr.clean_shell_command(["xcheck", "lane"], env=os.environ, lane=peer)
            self.assertIn('${EXPLABS_API_KEY:+"EXPLABS_API_KEY=$EXPLABS_API_KEY"}', cmd)
            self.assertNotIn("xpl_secret", cmd)
            other_cmd = herdr.clean_shell_command(["xcheck", "lane"], env=os.environ, lane=other)
            self.assertNotIn("EXPLABS_API_KEY", other_cmd)

    def test_launch_rechecks_live_free_price_and_isolates_db_and_key(self):
        peer = adapters.parse_lane("opencode:experiential/vendor/model:free")
        metadata = {peer.model: {"variants": []}}
        with patch.dict(os.environ, {"EXPLABS_API_KEY": "xpl_live", "OPENROUTER_API_KEY": "paid",
                                     "KILO_API_KEY": "kilo_tok", "OPENCODE_API_KEY": "zen"}, clear=False), \
                patch.object(models, "fetch", return_value={"data": [item()]}) as fetch, \
                patch.object(models, "client_metadata", return_value=metadata):
            log = self.work / "lane" / "stderr.log"
            spec = adapters._opencode_launch(peer, self.work, self.work / "message", log)
            env = lane.lane_env(spec, self.work)
        fetch.assert_called_once_with(models.EXPERIENTIAL, bearer="xpl_live")
        self.assertEqual(env["OPENCODE_DB"], str(log.parent / "opencode.db"))
        self.assertEqual(env["EXPLABS_API_KEY"], "xpl_live")
        self.assertNotIn("OPENROUTER_API_KEY", env)
        self.assertNotIn("KILO_API_KEY", env)
        self.assertNotIn("OPENCODE_API_KEY", env)
        config = json.loads(env["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(config["providers"]["experiential"]["env"], ["EXPLABS_API_KEY"])
        self.assertNotIn("apiKey", config["providers"]["experiential"]["settings"])
        self.assertNotIn("xpl_live", env["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(config["agents"]["title"]["model"], {"providerID": "experiential", "model": "vendor/model:free"})
        self.assertEqual(peer.pool, "opencode-experiential")

    def test_launch_refuses_missing_key_or_unconfirmed_free_offer(self):
        peer = adapters.parse_lane("opencode:experiential/vendor/model:free:high")
        with patch.dict(os.environ, {}, clear=False), \
                patch.object(models, "_keychain_experiential_key", return_value=None):
            os.environ.pop("EXPLABS_API_KEY", None)
            with self.assertRaises(adapters.Unavailable):
                adapters._opencode_launch(peer, self.work, self.work / "message", self.work / "stderr")
        with patch.dict(os.environ, {"EXPLABS_API_KEY": "xpl_live"}, clear=False), \
                patch.object(models, "fetch", return_value={"data": [item(pricing={"prompt": "0.1", "completion": "0.5"})]}):
            with self.assertRaises(adapters.Unavailable):
                adapters._opencode_launch(peer, self.work, self.work / "message", self.work / "stderr")

    def test_freeroster_treats_experiential_as_free_offer_not_default_pin(self):
        peer = adapters.parse_lane("opencode:experiential/vendor/model:free")
        self.assertTrue(freeroster.free_shaped(peer))
        self.assertIsNotNone(freeroster.default_pin_problem(peer, ()))
        self.assertEqual(freeroster.provider(peer), "experiential")
        self.assertEqual(freeroster.family(peer), "model")

    def test_isolated_native_diagnostics_read_lane_db(self):
        peer = adapters.parse_lane("opencode:experiential/vendor/model:free")
        directory = self.work / "lane-diag"
        directory.mkdir(parents=True)
        (directory / "activity.json").write_text('{"session_id":"session"}')
        db = sqlite3.connect(directory / "opencode.db")
        with db:
            db.execute("CREATE TABLE session_v2 (id, directory, time_created)")
            db.execute("CREATE TABLE session_message (session_id, type, data, time_updated, seq)")
            db.execute("INSERT INTO session_v2 VALUES (?, ?, ?)", ("session", str(directory / "work"), 101000))
            message = {"model": {"providerID": "experiential", "id": "vendor/model:free"}, "error": {
                "type": "provider.rate-limit", "status": 429, "message": "free_limit_reached",
                "response": {"headers": {"authorization": "Bearer xpl_secret"}, "body": "xpl_secret"}}}
            db.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?)", ("session", "assistant", json.dumps(message), 102000, 0))
        db.close()

        class Run:
            epoch = 100
            def store(self, name): return None
            def lane(self, name): return peer
            def lane_dir(self, name): return directory
            def workspace(self, name): return directory / "work"

        result = activity.opencode_failure(Run(), peer.name)
        self.assertEqual((result["type"], result["status"]), ("provider.rate-limit", 429))
        self.assertNotIn("xpl_secret", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
