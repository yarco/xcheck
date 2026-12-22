"""Local configuration must not change packet custody or import private files."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_xcheck as support
from xcheck import adapters, capacity, herdr, install, pools, settings


class LocalConfiguration(unittest.TestCase):
    def test_documented_default_roster_matches_shipped_pins(self):
        root = Path(__file__).resolve().parents[1]
        for path in ("Multi-Agent Cross-Check Protocol.md", "docs/reference.md"):
            text = (root / path).read_text(encoding="utf-8")
            table = text.split("## Roster\n", 1)[1].strip().split("\n\n", 1)[0]
            rows = [[value.strip(" `") for value in line.split("|")[1:3]] for line in table.splitlines()[2:]]
            self.assertEqual(rows, [[lane.name, lane.pool] for lane in adapters.DEFAULT_ROSTER], path)
        codex = next(l for l in adapters.DEFAULT_ROSTER if l.kind == "codex")
        for path in ("README.md", "docs/adoption.md"):
            self.assertIn(f"--lanes codex:{codex.model}:{codex.effort}", (root / path).read_text())

    def test_pool_limits_are_positive_integer_overrides(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(pools.LIMITS):
            cfg = Path(tmp) / "config.json"
            with patch.dict(os.environ, XCHECK_CONFIG=str(cfg)):
                for invalid in [None, [], {"grok": 0}, {"grok": True}, {"grok": "2"}, {"": 2}]:
                    cfg.write_text(json.dumps({"pool_concurrency": invalid}))
                    with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "positive integers"):
                        settings.load()
                cfg.write_text(json.dumps({"pool_concurrency": {"grok": 3}}))
                settings.apply()
                self.assertEqual(pools.LIMITS["grok"], 3)
                self.assertEqual(pools.LIMITS["agy-gemini"], 4)

    def test_missing_optional_config_preserves_current_private_setup(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"HOME": tmp}):
            with patch.dict(os.environ):
                os.environ.pop("XCHECK_CONFIG", None)
                before = adapters.DEFAULT_ROSTER, adapters.OPT_IN, herdr.CONTEXT_HELPER
                settings.apply()
                self.assertEqual((adapters.DEFAULT_ROSTER, adapters.OPT_IN, herdr.CONTEXT_HELPER), before)

    def test_explicit_missing_or_invalid_config_refuses_before_launch_without_echoing_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "private.json"
            env = {**os.environ, "XCHECK_CONFIG": str(cfg), "XCHECK_ROOT": str(Path(tmp) / "runs")}
            cases = (None, "private-secret-not-json", '{"credential":"private-secret"}',
                     '{"default_lanes":[]}', '{"free_roster":"relative.json"}',
                     '{"caller_context_helper":null}', '{"agy_rotate_command":"private-secret-relative"}',
                     '{"default_lanes":["private-secret"]}',
                     '{"default_lanes":["codex:x:high","codex:x:high"]}',
                     '{"opencode_accounts":["private-secret"]}',
                     '{"opencode_accounts":{"a":"private-secret.db"}}',
                     '{"opencode_accounts":{"a":"/tmp/private-secret.db","b":"/tmp/private-secret.db"}}',
                     '{"opencode_lanes_per_account":0}',
                     '{"opencode_lanes_per_account":true}',
                     '{"opencode_lanes_per_account":"5"}')
            for contents in cases:
                if contents is not None:
                    cfg.write_text(contents)
                result = subprocess.run([sys.executable, str(support.REPO / "bin/xcheck"),
                                         "run", "--base", str(Path(tmp) / "runs/demo"), "--orch", "other"],
                                        env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertNotIn("private-secret", result.stdout + result.stderr)
                self.assertFalse((Path(tmp) / "runs/demo/.launched").exists())

    def test_devin_is_opt_in_even_with_a_local_default_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            for selector in ("devin:swe-2-max", "devin:swe-2-flash-medium"):
                with self.subTest(selector=selector):
                    cfg.write_text(json.dumps({"default_lanes": ["codex:example:high", selector]}))
                    with patch.dict(os.environ, XCHECK_CONFIG=str(cfg)), \
                            patch.object(adapters, "DEFAULT_ROSTER", adapters.DEFAULT_ROSTER):
                        with self.assertRaisesRegex(ValueError, "Devin is opt-in"):
                            settings.apply()
            self.assertNotIn("devin", {lane.kind for lane in adapters.DEFAULT_ROSTER})
            self.assertIn(adapters.Lane("devin", "swe-2-flash-medium"), adapters.PINNED_OPT_IN)
            self.assertEqual(adapters.parse_lane("devin:swe-2-max").kind, "devin")

    def test_local_paths_are_consumed_without_installing_the_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            roster = root / "roster.json"
            roster.write_text(json.dumps({"lanes": ["opencode:demo-free"]}))
            helper = root / "context helper"
            helper.write_text("#!/bin/sh\nprintf '%s' '{\"state\":\"unconfirmed\"}'\nexit 2\n")
            helper.chmod(0o755)
            cfg = root / "config.json"
            cfg.write_text(json.dumps({"default_lanes": ["codex:example:high"],
                                       "caller_context_helper": str(helper), "free_roster": str(roster),
                                       "agy_rotate_command": str(root / "rotator")}))
            with patch.dict(os.environ, {"XCHECK_CONFIG": str(cfg)}), \
                 patch.multiple(adapters, DEFAULT_ROSTER=adapters.DEFAULT_ROSTER,
                                OPT_IN=adapters.OPT_IN, FREE_ROSTER=adapters.FREE_ROSTER), \
                 patch.object(herdr, "CONTEXT_HELPER", herdr.CONTEXT_HELPER), \
                 patch.object(capacity, "AGY_ROTATE", None):
                settings.apply()
                self.assertEqual(capacity.AGY_ROTATE, root / "rotator")
                self.assertEqual(adapters.DEFAULT_ROSTER, (adapters.Lane("codex", "example", "high"),))
                self.assertIn(adapters.Lane("opencode", "demo-free"), adapters.OPT_IN)
                self.assertEqual(herdr.resolve_caller(), (None, "caller-context state unconfirmed"))
            self.assertFalse(any(p.startswith("local/") or p.endswith(".json") for p in install.runtime_files()))

    def test_opencode_account_shapes_apply_or_refuse_without_echoing_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "config.json"
            same = root / "same.db"
            refused = {
                '{"opencode_accounts":["a"]}': "absolute store paths",
                '{"opencode_accounts":{"a":"relative.db"}}': "absolute store paths",
                '{"opencode_accounts":{"a":"/tmp/x.db","b":"/tmp/x.db"}}': "one store twice",
                json.dumps({"opencode_accounts": {"a": str(same), "b": str(same) + "/."}}): "one store twice",
                '{"opencode_lanes_per_account":0}': "positive integer",
                '{"opencode_lanes_per_account":true}': "positive integer",
                '{"opencode_lanes_per_account":"5"}': "positive integer",
            }
            for contents, message in refused.items():
                cfg.write_text(contents)
                with patch.dict(os.environ, {"XCHECK_CONFIG": str(cfg)}), self.subTest(contents=contents):
                    with self.assertRaisesRegex(ValueError, message):
                        settings.load()
            cfg.write_text(json.dumps({
                "opencode_accounts": {"b": str(root / "b.db"), "a": "~/opencode-a.db"},
                "opencode_lanes_per_account": 4,
            }))
            with patch.dict(os.environ, {"XCHECK_CONFIG": str(cfg)}), \
                    patch.object(adapters, "OPENCODE_ACCOUNTS", {}), \
                    patch.object(adapters, "OPENCODE_LANES_PER_ACCOUNT", 5):
                settings.apply()
                self.assertEqual(list(adapters.OPENCODE_ACCOUNTS), ["b", "a"])
                self.assertEqual(adapters.OPENCODE_ACCOUNTS["b"], root / "b.db")
                self.assertEqual(adapters.OPENCODE_ACCOUNTS["a"], Path.home() / "opencode-a.db")
                self.assertEqual(adapters.OPENCODE_LANES_PER_ACCOUNT, 4)


class ConfiguredRun(unittest.TestCase):
    setUp = support.EndToEnd.setUp
    xcheck = support.EndToEnd.xcheck
    second_base = support.EndToEnd.second_base

    def test_local_roster_excludes_orchestrator_and_cli_override_wins(self):
        cfg = self.root / "local.json"
        cfg.write_text(json.dumps({"default_lanes": ["codex:gpt-6.2-sol:high",
                                                    "claude:claude-opus-5-5:high"]}))
        result = self.xcheck("run", "--base", str(self.base), "--orch", "codex",
                             "--mode", "headless", "--skip-capacity",
                             env_extra={"XCHECK_CONFIG": str(cfg)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        rows = json.loads((self.base / "STATUS.json").read_text())["lanes"]
        self.assertEqual([row["lane"] for row in rows], ["claude-opus-5-5-high"])
        self.assertEqual(rows[0]["status"], "done")
        other = self.second_base()
        result = self.xcheck("run", "--base", str(other), "--orch", "other",
                             "--lanes", "codex:gpt-6.2-sol:high", "--mode", "headless",
                             "--skip-capacity", env_extra={"XCHECK_CONFIG": str(cfg)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        rows = json.loads((other / "STATUS.json").read_text())["lanes"]
        self.assertEqual([row["lane"] for row in rows], ["codex-gpt-6.2-sol-high"])
