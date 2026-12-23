"""Synthetic provider, guest-only admission, pinned routing and native completion."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from xcheck import adapters, agentastic, blind, capacity, environment, freeroster, models, run

SELECTOR = "agentastic:particle-1"
KILO = "opencode:kilo/particle-ai/particle-1:free"
OFFER = """**Particle-1 is free.** Guest access.
### Free coding with Particle-1

Select **Particle-1** (`agentastic:particle` or `agentastic:code-free`) by name to keep using the free coding model—1M context window, vision, 128k output, None/Low/High/Max thinking levels, and no daily request cap (including for guests). You can switch models in the same conversation with the model chip or `/model`. **Auto** can choose other models, so leave Particle-1 selected if you want to use only the free model.

### Particle-1 data retention and terms
"""
THREAD = "12345678-1234-1234-1234-123456789abc"
RECEIPT = dict(pinned=True, requested_model="agentastic:particle", effective_provider="agentastic",
               effective_model="agentastic:particle", fallbacks=[])


class Agentastic(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(agentastic, "HOME", self.root / "guest"))
        self.peer = adapters.parse_lane(SELECTOR)
        self.message = self.root / "message.txt"
        self.message.write_text("private input")

    def test_installation_checks_in_a_disposable_home_not_system_tmp(self):
        def check(binary, home, *args):
            self.assertEqual(home.parent, self.root)
            self.assertNotEqual(home, agentastic.HOME)
            self.assertTrue((home / ".agentastic").is_dir())
            return 0, {"--version": agentastic.VERSION, "--help": "--disable --no-daemon",
                       "exec": "--json --cd --effort --model --sandbox --web-search --no-subagents "
                               "--no-read-memories --ignore-user-config --ephemeral --skip-git-repo-check"}[args[0]]
        with patch.object(Path, "home", return_value=self.root), \
                patch.object(agentastic.shutil, "which", return_value="/example/agentastic"), \
                patch.object(agentastic, "_read", side_effect=check):
            self.assertEqual(agentastic.installation(), "/example/agentastic")
        self.assertFalse(list(self.root.glob(".xcheck-agentastic-check-*")))

    def test_free_lane_is_exact_and_counts_once_with_kilo(self):
        for bad in ["agentastic:auto", "agentastic:code-free", "agentastic:particle-1:low",
                    "opencode:agentastic/particle", "agentastic:astra"]:
            with self.assertRaises(ValueError):
                adapters.parse_lane(bad)
        lanes = adapters.parse_free_lanes([KILO, SELECTOR, SELECTOR])
        self.assertEqual(len(lanes), 2)
        self.assertTrue(capacity.read(self.peer).ok)
        self.assertTrue(freeroster.default_pin_problem(self.peer, []))
        self.assertEqual(freeroster.provider(self.peer), "agentastic")
        self.assertEqual(blind.model_family(lanes[0]), blind.model_family(self.peer))
        self.assertEqual(len(freeroster.select(lanes, 2, "seed")), 1)
        self.assertEqual(freeroster.select(lanes, 2, "seed", [self.peer]), [])
        self.assertEqual(freeroster.select([self.peer], 2, "seed"), [self.peer])

    def test_primary_source_only_and_cli_readiness_is_not_price_evidence(self):
        path = self.root / "sources.json"
        path.write_text(json.dumps({"agentastic": models.SOURCES["openrouter"]}))
        with self.assertRaises(ValueError):
            models.sources(path)
        for problem, state in [(None, "ready"), ("not installed", "needs-client-setup")]:
            with patch.object(models, "fetch", return_value=OFFER) as get, \
                    patch.object(agentastic, "problem", return_value=problem):
                report = models.discover({"agentastic"})
            get.assert_called_once_with(agentastic.OFFER, as_json=False)
            self.assertEqual([r["selector"] for r in report["models"]], [SELECTOR])
            self.assertEqual(report["models"][0]["state"], state)
            self.assertEqual(report["models"][0]["equivalents"], [KILO.split(":", 1)[1]])
            self.assertEqual(models.pin_status(report, [self.peer])[SELECTOR], "free")

    def test_no_guess_on_changed_or_missing_offer_even_on_explicit_add(self):
        for bad in ("", OFFER * 2, OFFER.replace("for guests", "for subscribers"),
                    OFFER.replace("agentastic:particle", "agentastic:auto"),
                    OFFER.replace("free coding", "paid coding"), OFFER.replace("is free.", "is now paid.")):
            with patch.object(models, "fetch", return_value=bad), patch.object(agentastic, "_read") as read:
                report = models.discover({"agentastic"})
                self.assertFalse(report["models"])
                self.assertEqual(models.pin_status(report, [self.peer])[SELECTOR], "unknown")
                with self.assertRaisesRegex(adapters.Unavailable, "inventory-unknown"):
                    adapters.launch(self.peer, self.root, self.message, self.root / "log", False)
                read.assert_not_called()

    def test_guest_identity_only_and_no_inherited_credentials(self):
        with patch.object(models, "fetch", return_value=OFFER), \
                patch.object(agentastic, "installation", return_value="/bin/agentastic"), \
                patch.object(agentastic, "_read") as read:
            for status in [(0, "Logged in with paid account"), (2, "Error"), (1, "not logged in?")]:
                read.return_value = status
                with self.assertRaises(adapters.Unavailable):
                    adapters.launch(self.peer, self.root, self.message, self.root / "log", False)
            for status in [(1, "Not logged in to Agentastic: run `agentastic login`, or set AGENTASTIC_API_KEY"),
                           (0, "Using Agentastic guest access (Code Free and Particle 1); sign up")]:
                read.return_value = status
                spec = adapters.launch(self.peer, self.root, self.message, self.root / "log", True)
                self.assertEqual(spec.stdin, self.message)
                self.assertNotIn("private input", " ".join(spec.argv))
                for opt, val in [("--sandbox", "read-only"), ("--model", "agentastic:particle"),
                                 ("--effort", "max"), ("--web-search", "disabled")]:
                    self.assertEqual(spec.argv[spec.argv.index(opt) + 1], val)
                for flag in ("--ignore-user-config", "--no-daemon", "--no-subagents", "--ephemeral"):
                    self.assertIn(flag, spec.argv)
            with patch.dict(os.environ, {"AGENTASTIC_API_KEY": "private", "AGENTASTIC_HOME": "/wrong",
                                         "EXPLABS_API_KEY": "private", "GITHUB_TOKEN": "private"}):
                env = environment.lane_env(spec, self.root)
            self.assertEqual(env["HOME"], str(agentastic.HOME))
            self.assertFalse(set(env.values()) & {"private", "/wrong"})
            self.assertIn("Do not use web", run._message(True, "agentastic"))

    def test_only_confirmed_thread_can_publish_including_recovery(self):
        path = agentastic.HOME / ".agentastic/model-routing" / (THREAD + ".json")
        path.parent.mkdir(parents=True)
        events = [{"type": "thread.started", "thread_id": THREAD}, {"type": "turn.started"},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": "draft"}},
                  {"type": "item.started", "item": {"type": "command_execution"}},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": "answer"}},
                  {"type": "turn.completed", "usage": {"input_tokens": 120, "output_tokens": 20, "extra": "secret"}}]
        log = self.root / "stream.jsonl"

        def replay(stream):
            log.write_text("".join(json.dumps(o) + "\n" for o in stream))
            return adapters.Reader.replay("agentastic", log, False, self.peer.model)

        self.assertFalse(replay(events).completed)
        for change in ({"pinned": False}, {"fallbacks": ["other"]}, {"effective_model": "other"},
                       {"effective_provider": "other"}, {"requested_model": "auto"}):
            path.write_text(json.dumps({**RECEIPT, **change}))
            self.assertFalse(replay(events).completed)
        path.write_text(json.dumps(RECEIPT))
        self.assertFalse(replay(events[:-1]).completed)
        self.assertFalse(replay(events[1:]).completed)
        self.assertFalse(replay(events[:1] + events).completed)
        self.assertEqual(replay(events[:4] + events[-1:]).text, "")
        self.assertFalse(agentastic.confirmed("../../" + THREAD))
        result = replay(events)
        self.assertEqual((result.completed, result.error, result.text), (True, None, "answer"))
        self.assertEqual(result.diagnostics, [{"kind": "agentastic_usage", "input_tokens": 120, "output_tokens": 20}])
        for message, kind in [("quota exhausted", "provider.quota"), ("429", "provider.rate-limit")]:
            result = replay(events[:-1] + [{"type": "turn.failed", "error": {"message": message + " private"}}])
            self.assertFalse(result.completed)
            self.assertEqual(result.diagnostics[0]["type"], kind)
            self.assertNotIn("private", result.error)
