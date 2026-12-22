"""Unit and end-to-end tests for two-phase double-blind result delivery."""

import io
import json
import os
import shutil
import signal
import stat
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import test_xcheck as support
from xcheck import activity, adapters, blind, files, run, settlement, validate


GOOD_ANSWER = f"### 1) VERDICT\nThe implementation is sound.\n6) PROOF: {support.TOKEN}\nRESULT_COMPLETE\n"
BAD_ANSWER = "### 1) VERDICT\nMissing the proof token and closing marker.\n"


def _make_run(base: Path, specs: list[str], *, blind_mode: bool = True, accounts: dict | None = None) -> files.Run:
    lanes = [adapters.parse_lane(s) for s in specs]
    current = files.Run(
        base=base,
        lanes={l.name: l for l in lanes},
        contract=support.CONTRACT,
        web=False,
        idle=0,
        cap=None,
        mode="headless",
        orch="other",
        started="2026-12-01T00:00:00Z",
        panes={},
        herdr={},
        capacity=False,
        roster_default=[l.name for l in lanes if l.name in {d.name for d in adapters.DEFAULT_ROSTER}],
        blind=blind_mode,
        accounts=accounts or {},
    )
    for name in current.lanes:
        current.lane_dir(name).mkdir(parents=True, exist_ok=True)
    if blind_mode:
        blind.create_key(base, current.lanes)
    current.save()
    return current


def _write_settled(current: files.Run, name: str, status: str, *, text: str = "", reason: str = "RESULT_COMPLETE",
                   seconds: int = 12, diagnostics: list | None = None) -> None:
    d = current.lane_dir(name)
    d.mkdir(parents=True, exist_ok=True)
    if text:
        target = current.result_path(name, draft=not blind.is_answering_status(status))
        target.write_text(text, encoding="utf-8")
    record = {
        "lane": name,
        "status": status,
        "reason": reason,
        "exit_code": 0 if status in ("done", "invalid") else 1,
        "error": None if status in ("done", "invalid") else reason,
        "ended": "2026-12-01T00:01:00Z",
        "result_bytes": len(text.encode("utf-8")),
        "stderr_tail": [],
        "diagnostics": diagnostics or [],
        "started": "2026-12-01T00:00:48Z",
        "seconds": seconds,
    }
    (d / "exit.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


class BlindUnit(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="xcheck-blind-unit-"))
        self.addCleanup(shutil.rmtree, self.base, True)
        support.stage(self.base)

    def test_create_key_is_0600_exclusive_and_maps_families(self):
        lanes = {
            l.name: l for l in (
                adapters.parse_lane("codex:gpt-6.2-sol:high"),
                adapters.parse_lane("agy:gemini-4-neon:high"),
                adapters.parse_lane("agy:gemini-4-hydrogen:high"),
                adapters.parse_lane("vibe:mistral-large-4-0:high"),
                adapters.parse_lane("vibe:zai-glm-5-3:high"),
                adapters.parse_lane("opencode:zai-coding-plan/glm-5.3"),
                adapters.parse_lane("cline:nvidia/nemotron-3.5-lightning-free"),
            )
        }
        key = blind.create_key(self.base, lanes)
        kp = blind.key_path(self.base)
        self.assertEqual(stat.S_IMODE(kp.stat().st_mode), 0o600)
        with self.assertRaises(FileExistsError):
            blind.create_key(self.base, lanes)
        ids = [entry["blind_id"] for entry in key["lanes"].values()]
        self.assertEqual(len(set(ids)), len(lanes))
        self.assertTrue(all(bid.startswith("r-") and len(bid) == 10 for bid in ids))
        self.assertEqual(set(key["order"]), set(ids))
        self.assertEqual(key["lanes"]["agy-gemini-4-neon-high"]["family"], "gemini")
        self.assertEqual(key["lanes"]["agy-gemini-4-hydrogen-high"]["family"], "gemini")
        self.assertEqual(key["lanes"]["vibe-mistral-large-4-0-high"]["family"], "mistral")
        self.assertEqual(key["lanes"]["vibe-zai-glm-5-3-high"]["family"], "glm")
        self.assertEqual(key["lanes"]["opencode-zai-coding-plan-glm-5.3"]["family"], "glm")
        self.assertEqual(key["lanes"]["cline-nvidia-nemotron-3.5-lightning-free"]["family"], "nemotron")

    def test_run_json_never_contains_blind_ids_and_legacy_loads_non_blind(self):
        current = _make_run(self.base, ["codex:gpt-6.2-sol:high", "claude:claude-opus-5-5:high"])
        raw = (self.base / "run.json").read_text(encoding="utf-8")
        key = blind.load_key(self.base)
        self.assertIn('"blind": true', raw)
        self.assertNotIn(key["xcheck_id"], raw)
        for entry in key["lanes"].values():
            self.assertNotIn(entry["blind_id"], raw)
        # Re-saving run.json (as Herdr placement does) preserves blind=True and never touches .blind-key.json.
        before_key = blind.key_path(self.base).read_bytes()
        current.panes["codex-gpt-6.2-sol-high"] = "pane-1"
        current.save()
        self.assertTrue(files.Run.load(self.base).blind)
        self.assertEqual(blind.key_path(self.base).read_bytes(), before_key)
        # Legacy run.json without 'blind' loads as False.
        parsed = json.loads((self.base / "run.json").read_text(encoding="utf-8"))
        del parsed["blind"]
        (self.base / "run.json").write_text(json.dumps(parsed), encoding="utf-8")
        self.assertFalse(files.Run.load(self.base).blind)

    def test_default_roster_alerts_name_non_answering_only_and_suppress_invalid(self):
        current = _make_run(self.base, ["codex:gpt-6.3-astra:low", "claude:claude-opus-5-5:high", "grok:grok-4.7:xhigh"])
        _write_settled(current, "codex-gpt-6.3-astra-low", "skipped", reason="reserve-low: 5% left")
        _write_settled(current, "claude-opus-5-5-high", "invalid", text=BAD_ANSWER, reason="missing PROOF line")
        _write_settled(current, "grok-4.7-xhigh", "failed", reason="402 quota exceeded")
        buf = io.StringIO()
        with redirect_stdout(buf):
            msgs = run._report_default_problems(current)
        out = buf.getvalue()
        self.assertEqual(len(msgs), 2, msgs)
        self.assertIn("codex-gpt-6.3-astra-low skipped: reserve-low", out)
        self.assertIn("grok-4.7-xhigh failed: 402 quota exceeded", out)
        self.assertNotIn("claude-opus-5-5-high", out)

    def test_materialize_uniform_mtime_pure_contract_groups_and_policy_count(self):
        current = _make_run(self.base, [
            "codex:gpt-6.2-sol:high",
            "agy:gemini-4-neon:high",
            "agy:gemini-4-hydrogen:high",
            "claude:claude-opus-5-5:high",
            "grok:grok-4.7:xhigh",
        ])
        _write_settled(current, "codex-gpt-6.2-sol-high", "done", text=GOOD_ANSWER, seconds=40,
                       reason="RESULT_COMPLETE; Codex MCP warning: dropped server")
        _write_settled(current, "agy-gemini-4-neon-high", "done", text=GOOD_ANSWER, seconds=180)
        _write_settled(current, "agy-gemini-4-hydrogen-high", "invalid", text=BAD_ANSWER, seconds=15,
                       reason="last line is not RESULT_COMPLETE; missing PROOF line; display unavailable: BrokenPipeError")
        _write_settled(current, "claude-opus-5-5-high", "done", text=GOOD_ANSWER, seconds=90,
                       reason="RESULT_COMPLETE; POLICY VIOLATION: mcp__paid__fetch succeeded",
                       diagnostics=[{"kind": "mcp_policy", "tool": "mcp__paid__fetch", "outcome": "succeeded"}])
        _write_settled(current, "grok-4.7-xhigh", "timeout", text="partial draft\n", reason="exceeded 60s cap", seconds=60)

        manifest = blind.materialize(current, settled_ts=1700000000.0)
        bdir = blind.blind_dir(self.base)
        self.assertTrue(bdir.is_dir())
        self.assertEqual(manifest["answered_count"], 4)
        self.assertEqual(manifest["no_answer_count"], 1)
        self.assertEqual(manifest["policy_violation_count"], 1)
        # All files in BASE/blind/ share one exact uniform mtime.
        mtimes = {int(p.stat().st_mtime) for p in bdir.iterdir()}
        self.assertEqual(mtimes, {1700000000})
        # Pure contract notes only: zero harness/display/MCP strings in MANIFEST.
        m_text = (bdir / "MANIFEST.json").read_text(encoding="utf-8")
        for forbidden in ("codex", "claude", "grok", "agy", "gemini", "BrokenPipeError", "mcp__paid__fetch"):
            self.assertNotIn(forbidden, m_text)
        # Only the two Gemini lanes receive an opaque correlation group tag; singletons omit it.
        grouped = [r for r in manifest["reviews"] if "group" in r]
        self.assertEqual(len(grouped), 2)
        self.assertEqual({r["group"] for r in grouped}, {"g-1"})
        # Persisted order matches .blind-key.json filtered to answered lanes.
        key = blind.load_key(self.base)
        grok_bid = key["lanes"]["grok-4.7-xhigh"]["blind_id"]
        expected_order = [bid for bid in key["order"] if bid != grok_bid]
        self.assertEqual([r["blind_id"] for r in manifest["reviews"]], expected_order)
        # Timeout draft lives at lanes/<lane>/draft.md and never enters BASE/blind/.
        self.assertTrue((self.base / "lanes" / "grok-4.7-xhigh" / "draft.md").is_file())
        self.assertFalse((bdir / f"{grok_bid}.md").exists())

    def test_interrupted_publish_never_materializes_blind_dir(self):
        current = _make_run(self.base, ["codex:gpt-6.2-sol:high", "claude:claude-opus-5-5:high"])
        _write_settled(current, "codex-gpt-6.2-sol-high", "done", text=GOOD_ANSWER)
        text = run.publish_status(current, all_settled=False)
        self.assertFalse(blind.blind_dir(self.base).exists())
        self.assertIn("| codex-gpt-6.2-sol-high | answered |", text)
        self.assertIn("| claude-opus-5-5-high | running |", text)
        self.assertIn("once all lanes settle", text)

    def test_adjudication_checks_idempotent_reveal_and_observer_immutability(self):
        current = _make_run(self.base, ["codex:gpt-6.2-sol:high", "claude:claude-opus-5-5:high"])
        _write_settled(current, "codex-gpt-6.2-sol-high", "done", text=GOOD_ANSWER, seconds=22)
        with self.assertRaisesRegex(ValueError, "still pending"):
            blind.reveal(current)
        _write_settled(current, "claude-opus-5-5-high", "invalid", text=BAD_ANSWER, seconds=33,
                       reason="last line is not RESULT_COMPLETE; missing PROOF line")
        # Readers can arrive after the last lane exits but before the supervisor publishes.
        self.assertTrue(json.loads(run.status_json(current))["blind"].get("pending"))
        self.assertNotIn("Adjudicate blind", run.render_status(current))
        with self.assertRaisesRegex(ValueError, "wait"):
            blind.reveal(current)
        self.assertFalse(blind.reveal_path(self.base).exists())
        run.publish_status(current, all_settled=True)
        orig_status = [(self.base / f).read_bytes() for f in ("STATUS.json", "STATUS.md")]
        reviews = json.loads((blind.blind_dir(self.base) / "MANIFEST.json").read_text())["reviews"]
        bids = [r["blind_id"] for r in reviews]

        # Reject empty, missing-id, and forbidden-location adjudication files.
        empty = self.base / "empty.md"
        empty.write_text("", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "empty"):
            blind.reveal(current, empty)
        partial = self.base / "partial.md"
        partial.write_text(f"# Rulings\n- {bids[0]}: confirmed\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, bids[1]):
            blind.reveal(current, partial)
        inside_blind = blind.blind_dir(self.base) / "adj.md"
        inside_blind.write_text(f"{bids[0]} {bids[1]}\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "must not live inside"):
            blind.reveal(current, inside_blind)
        inside_blind.unlink()

        # Valid adjudication reveals cleanly, writes immutable 0600 reveal.json, leaves STATUS.* untouched.
        adj = self.base / "ADJUDICATION.blind.md"
        adj.write_text(f"# Blind rulings\n- {bids[0]}: confirmed\n- {bids[1]}: rejected\n", encoding="utf-8")
        out_json = json.loads(blind.reveal(current, adj, as_json=True))
        self.assertTrue(out_json["revealed"])
        self.assertEqual(len(out_json["mapping"]), 2)
        self.assertEqual(stat.S_IMODE(blind.reveal_path(self.base).stat().st_mode), 0o600)
        first_reveal = blind.reveal_path(self.base).read_bytes()
        # Second reveal with a different file must not overwrite reveal.json or STATUS.*.
        adj2 = self.base / "ADJUDICATION2.blind.md"
        adj2.write_text(f"other {bids[0]} {bids[1]}\n", encoding="utf-8")
        out_md = blind.reveal(current, adj2, as_json=False)
        self.assertIn("## Attribution", out_md)
        self.assertIn("codex-gpt-6.2-sol-high", out_md)
        self.assertIn("claude-opus-5-5-high", out_md)
        self.assertEqual(blind.reveal_path(self.base).read_bytes(), first_reveal)
        self.assertEqual([(self.base / f).read_bytes() for f in ("STATUS.json", "STATUS.md")], orig_status)

    def test_activity_collapses_settled_answering_lanes_until_reveal(self):
        current = _make_run(self.base, ["codex:gpt-6.2-sol:high", "claude:claude-opus-5-5:high"])
        _write_settled(current, "codex-gpt-6.2-sol-high", "invalid", text=BAD_ANSWER, reason="missing PROOF line")
        (current.lane_dir("codex-gpt-6.2-sol-high") / "activity.json").write_text(
            json.dumps({"events": 99, "completed_tools": 7}), encoding="utf-8"
        )
        snap = activity.snapshot(current, "codex-gpt-6.2-sol-high")
        self.assertEqual(snap["status"], "answered")
        self.assertNotIn("stream", snap)
        # Running peer keeps full progress metadata.
        (current.lane_dir("claude-opus-5-5-high") / "phase.json").write_text(
            json.dumps({"phase": "running"}), encoding="utf-8"
        )
        live_snap = activity.snapshot(current, "claude-opus-5-5-high")
        self.assertEqual(live_snap["phase"]["phase"], "running")


class BlindEndToEnd(unittest.TestCase):
    """End-to-end headless runs verifying default blind delivery and read-only reveal."""

    setUp = support.EndToEnd.setUp
    xcheck = support.EndToEnd.xcheck

    def test_multi_lane_default_blind_end_to_end_and_reveal(self):
        lanes = "codex:gpt-6.2-sol:high,claude:claude-opus-5-5:high,agy:gemini-4-hydrogen:high,agy:gemini-4-hydrogen:medium"
        p = self.xcheck("run", "--base", str(self.base), "--orch", "other",
                        "--lanes", lanes, "--mode", "headless", "--skip-capacity")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        # No named RESULT-*.md files in BASE; blind bundle lives strictly inside BASE/blind/.
        self.assertEqual(list(self.base.glob("RESULT-*.md")), [])
        self.assertFalse((self.root / ".blind").exists())
        bdir = blind.blind_dir(self.base)
        self.assertTrue(bdir.is_dir())
        manifest = json.loads((bdir / "MANIFEST.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["answered_count"], 4)
        self.assertEqual(manifest["no_answer_count"], 0)
        # Uniform mtimes across the entire blind bundle.
        self.assertEqual(len({int(f.stat().st_mtime) for f in bdir.iterdir()}), 1)
        # Both Gemini lanes share opaque group g-1; Codex and Claude have no group tag.
        grouped = [r for r in manifest["reviews"] if "group" in r]
        self.assertEqual(len(grouped), 2)
        self.assertEqual({r["group"] for r in grouped}, {"g-1"})
        # Anti-self-attribution instruction reached peers; view.log does not echo answer body or RESULT-.
        for name in ("codex-gpt-6.2-sol-high", "claude-opus-5-5-high"):
            msg = (self.base / "lanes" / name / "message.txt").read_text(encoding="utf-8")
            self.assertIn("Do not identify which lane you are", msg)
            view = (self.base / "lanes" / name / "view.log").read_text(encoding="utf-8")
            self.assertNotIn("RESULT-", view)
            self.assertIn("answered (blind)", view)
        # Pre-reveal `status` and `status --json` hide `done` vs `invalid` and timings on named rows.
        st_md = self.xcheck("status", "--base", str(self.base))
        self.assertEqual(st_md.returncode, 0, st_md.stderr)
        self.assertIn("blinded until reveal", st_md.stdout)
        self.assertIn("xcheck status --base", st_md.stdout)
        st_json = json.loads(self.xcheck("status", "--base", str(self.base), "--json").stdout)
        self.assertEqual({r["status"] for r in st_json["lanes"]}, {"answered"})
        self.assertTrue(all("seconds" not in r for r in st_json["lanes"]))
        # `--adjudication` without `--reveal` is refused (exit 2).
        adj = self.base / "ADJUDICATION.blind.md"
        adj.write_text("# Rulings\n" + "\n".join(f"- {r['blind_id']}: confirmed" for r in manifest["reviews"]) + "\n")
        bad_cli = self.xcheck("status", "--base", str(self.base), "--adjudication", str(adj))
        self.assertEqual(bad_cli.returncode, 2)
        # Reveal with adjudication succeeds, prints attribution & correlation, preserves STATUS.*.
        before_status = (self.base / "STATUS.json").read_bytes()
        rev = self.xcheck("status", "--base", str(self.base), "--reveal", "--adjudication", str(adj), "--json")
        self.assertEqual(rev.returncode, 0, rev.stderr)
        data = json.loads(rev.stdout)
        self.assertEqual({r["status"] for r in data["lanes"]}, {"done"})
        self.assertEqual(set(data["correlation_groups"]["gemini"]),
                         {"agy-gemini-4-hydrogen-high", "agy-gemini-4-hydrogen-medium"})
        self.assertEqual((self.base / "STATUS.json").read_bytes(), before_status)

    def test_single_survivor_stays_blind_while_skip_is_named_immediately(self):
        # Codex skips (reserve-low, named immediately); OpenCode answers (1 survivor, stays blind).
        lanes = "codex:gpt-6.3-astra:low,opencode:muse-spark-1.3-contributor-free"
        p = self.xcheck("run", "--base", str(self.base), "--orch", "other",
                        "--lanes", lanes, "--mode", "headless", capacity="reserve-low")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("DEFAULT-ROSTER PROBLEM — codex-gpt-6.3-astra-low skipped: reserve-low:", p.stdout)
        status = json.loads((self.base / "STATUS.json").read_text())
        by_lane = {r["lane"]: r for r in status["lanes"]}
        self.assertEqual(by_lane["codex-gpt-6.3-astra-low"]["status"], "skipped")
        self.assertEqual(by_lane["opencode-muse-spark-1.3-contributor-free"],
                         {"lane": "opencode-muse-spark-1.3-contributor-free", "status": "answered"})
        self.assertEqual(status["blind"]["answered_count"], 1)
        self.assertTrue((blind.blind_dir(self.base) / "MANIFEST.json").is_file())
        self.assertEqual(list(self.base.glob("RESULT-*.md")), [])

    def test_zero_answers_auto_reveals_with_full_named_errors(self):
        lanes = "codex:gpt-6.2-sol:high,claude:claude-opus-5-5:high"
        p = self.xcheck("run", "--base", str(self.base), "--orch", "other",
                        "--lanes", lanes, "--mode", "headless", "--skip-capacity", mode="error")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(blind.blind_dir(self.base).exists())
        self.assertIn("auto-revealed: 0 answering lanes", p.stdout)
        rows = {r["lane"]: r for r in json.loads((self.base / "STATUS.json").read_text())["lanes"]}
        self.assertEqual({r["status"] for r in rows.values()}, {"failed"})
        self.assertIn("usage limit", rows["codex-gpt-6.2-sol-high"]["reason"])
        self.assertIn("hit your limit", rows["claude-opus-5-5-high"]["reason"])

    def test_supervisor_crash_and_wait_takeover_preserve_blind_order_and_uniform_mtime(self):
        lanes = "codex:gpt-6.2-sol:high,claude:claude-opus-5-5:high"
        d = self.xcheck("run", "--base", str(self.base), "--orch", "other",
                        "--lanes", lanes, "--mode", "headless", "--skip-capacity", "--detach", mode="slow")
        self.assertEqual(d.returncode, 0, d.stdout + d.stderr)
        # Bounded wait while pending: exit 3, no blind/ yet.
        pending = self.xcheck("wait", "--base", str(self.base), "--timeout", "1", mode="slow")
        self.assertEqual(pending.returncode, 3, pending.stdout + pending.stderr)
        self.assertFalse(blind.blind_dir(self.base).exists())
        self.assertIn("Keep answering lanes blinded until reveal", pending.stdout)
        # Kill supervisor; wait takes over and deterministically materializes BASE/blind/.
        os.kill(int((self.base / "supervisor.pid").read_text()), signal.SIGKILL)
        w = self.xcheck("wait", "--base", str(self.base), mode="slow")
        self.assertEqual(w.returncode, 0, w.stdout + w.stderr)
        key = blind.load_key(self.base)
        manifest = json.loads((blind.blind_dir(self.base) / "MANIFEST.json").read_text())
        self.assertEqual([r["blind_id"] for r in manifest["reviews"]], key["order"])
        self.assertEqual(len({int(f.stat().st_mtime) for f in blind.blind_dir(self.base).iterdir()}), 1)

    def test_timeout_draft_excluded_from_blind_set_and_surfaced_at_reveal(self):
        lanes = "opencode:opencode/space-bunny-free,codex:gpt-6.2-sol:high"
        p = self.xcheck("run", "--base", str(self.base), "--orch", "other",
                        "--lanes", lanes, "--mode", "headless", "--skip-capacity",
                        "--cap", "3", mode="draft-rewrite", env_extra={"FAKE_DELAY": "6"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        # Codex finished `done` (1 blind answer); OpenCode timed out with a draft excluded from BASE/blind/.
        manifest = json.loads((blind.blind_dir(self.base) / "MANIFEST.json").read_text())
        self.assertEqual(manifest["answered_count"], 1)
        self.assertEqual(manifest["no_answer_count"], 1)
        for f in blind.blind_dir(self.base).glob("r-*.md"):
            self.assertNotIn("EARLY candidate", f.read_text(encoding="utf-8"))
        self.assertEqual(list(self.base.glob("RESULT-*.md")), [])
        draft = self.base / "lanes" / "opencode-space-bunny-free" / "draft.md"
        self.assertTrue(draft.is_file())
        self.assertIn("EARLY candidate", draft.read_text(encoding="utf-8"))
        rev = json.loads(self.xcheck("status", "--base", str(self.base), "--reveal", "--json").stdout)
        self.assertEqual(rev["drafts"]["opencode-space-bunny-free"], "lanes/opencode-space-bunny-free/draft.md")

    def test_zen_accounts_hidden_pre_reveal_and_shown_post_reveal(self):
        stores = {}
        for name in ("a", "b"):
            path = self.root / f"{name}.db"
            path.write_text("credential\n")
            stores[name] = path
        cfg = self.root / "zen.json"
        cfg.write_text(json.dumps({"opencode_accounts": {k: str(v) for k, v in stores.items()},
                                   "opencode_lanes_per_account": 5}))
        p = self.xcheck(
            "run", "--base", str(self.base), "--orch", "codex",
            "--lanes", "opencode:opencode/muse-spark-1.3-contributor-free,opencode:opencode/space-bunny-free",
            "--mode", "headless", "--skip-capacity",
            env_extra={"XCHECK_CONFIG": str(cfg)},
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("OpenCode accounts", (self.base / "supervisor.log").read_text())
        self.assertNotIn("(a)", (self.base / "STATUS.md").read_text())
        rev_md = self.xcheck("status", "--base", str(self.base), "--reveal").stdout
        self.assertIn("(a)", rev_md)
        self.assertIn("(b)", rev_md)

    def test_single_lane_run_stays_non_blind_automatically(self):
        p = self.xcheck("run", "--base", str(self.base), "--orch", "other",
                        "--lanes", "codex:gpt-6.2-sol:high", "--mode", "headless", "--skip-capacity")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(json.loads((self.base / "run.json").read_text())["blind"])
        self.assertFalse(blind.key_path(self.base).exists())
        self.assertFalse(blind.blind_dir(self.base).exists())
        self.assertTrue((self.base / "RESULT-codex-gpt-6.2-sol-high.md").is_file())


class StructuredFindingsAndDiversity(unittest.TestCase):
    def test_singleton_preservation_same_family_dedup_and_jaccard(self):
        # Two GPT lanes (same family) report F_shared and F_gpt_only -> counts as ONE independent family!
        # Claude reports F_shared and F_claude_singleton.
        # Gemini reports ONLY F_gemini_singleton (critical singleton that majority vote would drop!).
        gpt_a = (
            "### 1) VERDICT\nReview.\n```xcheck-findings\n"
            '[{"id": "F1", "severity": "high", "location": "core.py:10", "claim": "Race on lock"}, '
            '{"id": "F2", "severity": "medium", "location": "core.py:50", "claim": "Leaked fd"}]\n'
            "```\nPROOF: tok\nRESULT_COMPLETE\n"
        )
        gpt_b = (
            "### 1) VERDICT\nReview.\n```xcheck-findings\n"
            '[{"id": "A", "severity": "high", "location": "core.py:10", "claim": "race on lock!"}, '
            '{"id": "B", "severity": "medium", "location": "core.py:50", "claim": "Leaked fd"}]\n'
            "```\nPROOF: tok\nRESULT_COMPLETE\n"
        )
        claude = (
            "### 1) VERDICT\nReview.\n```xcheck-findings\n"
            '[{"id": "C1", "severity": "high", "location": "core.py:10", "claim": "Race on lock"}, '
            '{"id": "C2", "severity": "low", "location": "cli.py:8", "claim": "Typo in help"}]\n'
            "```\nPROOF: tok\nRESULT_COMPLETE\n"
        )
        gemini = (
            "### 1) VERDICT\nReview.\n```xcheck-findings\n"
            '[{"id": "G1", "severity": "critical", "location": "auth.py:99", "claim": "Auth bypass"}]\n'
            "```\nPROOF: tok\nRESULT_COMPLETE\n"
        )
        summary = blind.summarize_findings([
            ("codex-a", "gpt", gpt_a),
            ("codex-b", "gpt", gpt_b),
            ("claude-a", "claude", claude),
            ("agy-a", "gemini", gemini),
        ])
        self.assertIsNotNone(summary)
        self.assertEqual(summary["total_unique_findings"], 4)
        # Only "Race on lock" is reported by >= 2 independent families (gpt + claude).
        # "Leaked fd" was reported by two GPT lanes (same family -> 1 family -> singleton!).
        self.assertEqual(summary["corroborated_count"], 1)
        self.assertEqual(summary["singleton_count"], 3)
        self.assertEqual(summary["corroborated"][0]["claim"], "Race on lock")
        self.assertEqual(summary["corroborated"][0]["independent_families"], 2)
        singleton_claims = [s["claim"] for s in summary["singletons"]]
        self.assertEqual(singleton_claims[0], "Auth bypass")  # critical singleton ranked first & preserved!
        self.assertIn("Leaked fd", singleton_claims)
        self.assertIn("Typo in help", singleton_claims)
        # Pairwise Jaccard across {claude, gemini, gpt}:
        # claude={race, typo}, gpt={race, fd}, gemini={auth}
        # J(claude, gpt) = 1/3 = 0.3333; J(claude, gemini) = 0; J(gemini, gpt) = 0 -> mean = 0.1111
        pairs = {tuple(p["pair"]): p["jaccard"] for p in summary["pairwise_jaccard"]}
        self.assertAlmostEqual(pairs[("claude", "gpt")], 1 / 3, places=4)
        self.assertEqual(pairs[("claude", "gemini")], 0.0)
        self.assertEqual(pairs[("gemini", "gpt")], 0.0)
        self.assertAlmostEqual(summary["mean_jaccard"], (1 / 3) / 3, places=4)

    def test_blind_manifest_hides_family_names_and_reveal_attributes_structured_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "run"
            base.mkdir()
            (base / "PACKET.md").write_text("# R\nProof target: evidence/t.txt\n", encoding="utf-8")
            (base / "PROMPT.md").write_text("RESULT_REQUIRE: VERDICT\n", encoding="utf-8")
            (base / "evidence").mkdir()
            (base / "evidence" / "t.txt").write_text("TOK\n", encoding="utf-8")
            contract = validate.preflight(base)
            l1 = adapters.parse_lane("codex:gpt-6.2-sol:high")
            l2 = adapters.parse_lane("claude:claude-opus-5-5:high")
            r = files.Run(
                base=base, lanes={l1.name: l1, l2.name: l2}, contract=contract,
                web=False, idle=0, cap=None, mode="headless", orch="other",
                started=files.now(), panes={}, herdr={}, blind=True,
            )
            for name in r.lanes:
                r.lane_dir(name).mkdir(parents=True)
            key = blind.create_key(base, r.lanes)
            r.save()

            # Per-lane deterministic order seed differs across lanes and stays stable.
            s1 = blind.lane_order_seed(base, l1.name)
            s2 = blind.lane_order_seed(base, l2.name)
            self.assertIsNotNone(s1)
            self.assertEqual(s1, blind.lane_order_seed(base, l1.name))
            self.assertNotEqual(s1, s2)

            ans1 = (
                "### 1) VERDICT\nFound race.\n```xcheck-findings\n"
                '[{"severity": "high", "location": "a.py:1", "claim": "Race condition"}]\n'
                "```\nPROOF: TOK\nRESULT_COMPLETE\n"
            )
            ans2 = (
                "### 1) VERDICT\nFound race + leak.\n```xcheck-findings\n"
                '[{"severity": "high", "location": "a.py:1", "claim": "Race condition"}, '
                '{"severity": "critical", "location": "b.py:2", "claim": "Secret leak"}]\n'
                "```\nPROOF: TOK\nRESULT_COMPLETE\n"
            )
            for name, text in ((l1.name, ans1), (l2.name, ans2)):
                reader = adapters.Reader(r.lane(name).kind, False)
                reader.completed = True
                reader.text = text
                settlement.publish(r, name, reader, settlement.Outcome(started=time.time(), code=0))

            manifest = blind.materialize(r)
            manifest_raw = (blind.blind_dir(base) / "MANIFEST.json").read_text(encoding="utf-8")
            manifest_md = (blind.blind_dir(base) / "MANIFEST.md").read_text(encoding="utf-8")
            # Zero model/family/lane leakage before reveal!
            for secret in (l1.name, l2.name, "gpt", "claude", "codex", "opus"):
                self.assertNotIn(secret, manifest_raw.lower())
                self.assertNotIn(secret, manifest_md.lower())
            self.assertEqual(manifest["findings"]["corroborated_count"], 1)
            self.assertEqual(manifest["findings"]["singleton_count"], 1)
            self.assertEqual(manifest["findings"]["singletons"][0]["claim"], "Secret leak")
            self.assertIn("Structured findings (singleton-preserving)", manifest_md)

            # Reveal attributes real lanes & families cleanly.
            rev_json = json.loads(blind.reveal(r, as_json=True))
            self.assertEqual(rev_json["findings"]["corroborated_count"], 1)
            self.assertEqual(rev_json["findings"]["singletons"][0]["reviewers"], [l2.name])
            self.assertEqual(rev_json["findings"]["singletons"][0]["families"], ["claude"])
            rev_md = blind.reveal(r, as_json=False)
            self.assertIn("Structured findings (singleton-preserving)", rev_md)
            self.assertIn(l2.name, rev_md)


if __name__ == "__main__":
    unittest.main()
