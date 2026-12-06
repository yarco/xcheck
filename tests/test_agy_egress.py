"""Machine-local per-account Agy egress integration and non-Agy proxy scrubbing."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xcheck import adapters, agy, capacity, settings
from xcheck.environment import lane_env


class AgyEgressIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def make_helper(self, code: int = 0, payload: dict | None = None) -> Path:
        helper = self.root / "egress"
        body = json.dumps(payload or {
            "proxy_url": "http://127.0.0.1:49111",
            "installation_ids": {"antigravity-cli/installation_id": "uuid-demo"},
        })
        helper.write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "if sys.argv[1:2] == ['resolve']:\n"
            "    _ = sys.stdin.read()\n"
            f"    print({body!r})\n"
            f"    sys.exit({code})\n"
            "sys.exit(0)\n"
        )
        helper.chmod(helper.stat().st_mode | stat.S_IXUSR)
        return helper

    def test_lane_env_scrubs_orchestrator_proxy_vars_for_non_agy_lanes(self):
        hostile = {
            "HTTP_PROXY": "http://127.0.0.1:49121",
            "HTTPS_PROXY": "http://127.0.0.1:49121",
            "http_proxy": "http://127.0.0.1:49121",
            "https_proxy": "http://127.0.0.1:49121",
            "ALL_PROXY": "socks5://127.0.0.1:49121",
            "NO_PROXY": "example.com",
            "no_proxy": "*",
            "GLOBAL_AGENT_HTTPS_PROXY": "http://127.0.0.1:49121",
            "npm_config_https_proxy": "http://127.0.0.1:49121",
            "grpc_proxy": "http://127.0.0.1:49121",
            "REQUEST_METHOD": "GET",
            "AGY_EGRESS_EXPLICIT": "1",
            "AGY_EGRESS_SANDBOXED": "1",
            "AGYS_REAL_HOME": "/tmp/fake-home",
            "GEMINI_HOME": "/tmp/fake-gemini",
        }
        with patch.dict(os.environ, hostile):
            env = lane_env(adapters.Launch(["codex"], None, kind="codex"), self.root)
        for key in hostile:
            self.assertNotIn(key, env)

    def test_settings_applies_agy_egress_command(self):
        helper = self.make_helper()
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps({"agy_egress_command": str(helper)}))
        with patch.dict(os.environ, {"XCHECK_CONFIG": str(cfg)}), \
             patch.object(adapters, "AGY_EGRESS", None), \
             patch.object(capacity, "AGY_EGRESS", None):
            settings.apply()
            self.assertEqual(adapters.AGY_EGRESS, helper)
            self.assertEqual(capacity.AGY_EGRESS, helper)

    def test_agy_egress_config_injects_proxy_env_and_fails_closed_on_error(self):
        good = self.make_helper(code=0)
        with patch.object(adapters, "AGY_EGRESS", good):
            env, ids = adapters.agy_egress_config({"refresh_token": "rt-demo"})
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            self.assertEqual(env[k], "http://127.0.0.1:49111")
        self.assertEqual(env["NO_PROXY"], "127.0.0.1,localhost,::1")
        self.assertEqual(env["AGY_EGRESS_EXPLICIT"], "1")
        self.assertEqual(ids, {"antigravity-cli/installation_id": "uuid-demo"})

        bad = self.make_helper(code=1)
        with patch.object(adapters, "AGY_EGRESS", bad):
            with self.assertRaises(adapters.Unavailable):
                adapters.agy_egress_config({"refresh_token": "rt-demo"})

        bad_url = self.make_helper(code=0, payload={"proxy_url": "http://198.51.100.1:8080"})
        with patch.object(adapters, "AGY_EGRESS", bad_url):
            with self.assertRaises(adapters.Unavailable):
                adapters.agy_egress_config({"refresh_token": "rt-demo"})

    def test_agy_seatbelt_profile_enforces_loopback_network_when_enabled(self):
        sb = adapters._agy_profile(self.root / "agy.sb", self.root, self.root, self.root, loopback_network_only=True)
        text = sb.read_text()
        self.assertIn("(deny network-outbound (remote ip))", text)
        self.assertIn('(allow network-outbound (remote tcp "localhost:*"))', text)

        sb_default = adapters._agy_profile(self.root / "agy2.sb", self.root, self.root, self.root, loopback_network_only=False)
        self.assertNotIn("deny network-outbound", sb_default.read_text())

    def test_capacity_agy_argv_wraps_with_egress_and_seatbelt(self):
        helper = self.make_helper()
        with patch.object(capacity, "AGY_EGRESS", helper):
            argv = capacity._agy_argv(["-p", "/usage"])
        self.assertEqual(argv[:7], [str(helper), "exec", "--mode", "strict", "--live-cli", "--seatbelt", "--"])
        self.assertEqual(argv[-2:], ["-p", "/usage"])

    def test_unverified_cli_version_never_runs_usage(self):
        lane = adapters.Lane("agy", "gemini-4-neon")
        for code, output, reason in ((71, "1.5.24", "exit 71"),
                                     (0, "build 2026 error 12 line 4", "unrecognized"),
                                     (0, "1.1.10", "predates")):
            with self.subTest(code=code, output=output), patch.object(
                capacity.subprocess, "run", return_value=subprocess.CompletedProcess([], code, output, "")
            ) as probe:
                reading = capacity.read(lane)
                self.assertEqual(reading.status, "capacity-unknown")
                self.assertIn(reason, reading.note)
                probe.assert_called_once()

    def test_inventory_applies_egress_proxy_and_seatbelt(self):
        helper = self.make_helper()
        captured = {}
        real_run = agy.subprocess.run
        def fake_run(cmd, *args, **kwargs):
            if cmd and Path(cmd[0]) == helper:
                return real_run(cmd, *args, **kwargs)
            captured["cmd"] = cmd
            captured["env"] = kwargs["env"]
            return type("P", (), {"stdout": "", "returncode": 1})()
        with patch.object(adapters, "AGY_EGRESS", helper), \
             patch.object(adapters, "agy_login", return_value={"refresh_token": "rt-demo"}), \
             patch.object(agy.subprocess, "run", side_effect=fake_run):
            agy.inventory("gemini-4-neon")
        self.assertEqual(captured["env"]["HTTPS_PROXY"], "http://127.0.0.1:49111")
        self.assertIn("/usr/bin/sandbox-exec", " ".join(captured["cmd"]))


if __name__ == "__main__":
    unittest.main()
