"""Herdr N-aware layout planning, two-phase placement, binding verification, and launch env hygiene."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from xcheck import environment, herdr, run as runmod
from xcheck.files import hold_life
from xcheck.types import Lane


class TestLayoutPlanner(unittest.TestCase):
    def test_phone_always_falls_back_to_headless(self):
        for n in range(1, 11):
            plan = herdr.plan_layout(n, 80, 24)
            self.assertEqual(plan.kind, "headless", (n, plan))
            self.assertIn("80 by 24", plan.reason)
            self.assertIn("100 by 14", plan.reason)

    def test_narrow_desktop_120x50_uses_dedicated_tab_grids(self):
        for n in (1, 2, 3):
            plan = herdr.plan_layout(n, 120, 50)
            self.assertEqual(plan.kind, "tab_grid", (n, plan))
            self.assertEqual(plan.tabs, 1)
            self.assertEqual((plan.rows, plan.cols), (n, 1))
        plan12 = herdr.plan_layout(12, 120, 50)
        self.assertEqual(plan12.kind, "tab_grid")
        self.assertEqual(plan12.tabs, 4)
        self.assertEqual((plan12.rows, plan12.cols), (3, 1))
        self.assertEqual(herdr.plan_layout(13, 120, 50).kind, "headless")

    def test_laptop_180x42_and_206x59_matrix(self):
        for width, height in ((180, 42), (206, 59)):
            for n in (1, 2, 3):
                plan = herdr.plan_layout(n, width, height)
                self.assertEqual(plan.kind, "side_column", (width, height, n, plan))
                self.assertEqual((plan.rows, plan.cols, plan.tabs), (n, 1, 1))
                self.assertGreaterEqual(plan.cell_width, herdr.MIN_SIDE_CELL_WIDTH)
                self.assertGreaterEqual(plan.cell_height, herdr.MIN_CELL_HEIGHT)
            for n in (4, 5, 6):
                plan = herdr.plan_layout(n, width, height)
                self.assertEqual(plan.kind, "tab_grid", (width, height, n, plan))
                self.assertEqual(plan.tabs, 1)
                self.assertLessEqual(plan.rows, herdr.MAX_GRID_ROWS)
                self.assertGreaterEqual(plan.rows * plan.cols, n)
                self.assertGreaterEqual(plan.cell_width, herdr.MIN_GRID_CELL_WIDTH)
                self.assertGreaterEqual(plan.cell_height, herdr.MIN_CELL_HEIGHT)
            for n in (7, 8, 9, 10, 12):
                plan = herdr.plan_layout(n, width, height)
                self.assertEqual(plan.kind, "tab_grid", (width, height, n, plan))
                self.assertEqual(plan.tabs, 2)
                self.assertGreaterEqual(plan.tabs * plan.rows * plan.cols, n)
                self.assertGreaterEqual(plan.cell_width, herdr.MIN_GRID_CELL_WIDTH)
                self.assertGreaterEqual(plan.cell_height, herdr.MIN_CELL_HEIGHT)
            overflow = herdr.plan_layout(25, width, height)
            self.assertEqual(overflow.kind, "headless")
            self.assertIn("cannot fit 25 readable panes", overflow.reason)

    def test_desktop_240x60_and_ultrawide_340x70_matrix(self):
        for n in range(1, 4):
            self.assertEqual(herdr.plan_layout(n, 240, 60).kind, "side_column")
            self.assertEqual(herdr.plan_layout(n, 340, 70).kind, "side_column")
        for n in range(4, 10):
            plan = herdr.plan_layout(n, 240, 60)
            self.assertEqual(plan.kind, "tab_grid", (n, plan))
            self.assertEqual(plan.tabs, 1)
            self.assertLessEqual(plan.rows, herdr.MAX_GRID_ROWS)
            self.assertGreaterEqual(plan.cell_width, herdr.MIN_GRID_CELL_WIDTH)
            self.assertGreaterEqual(plan.cell_height, herdr.MIN_CELL_HEIGHT)
        # 10..18 lanes on 240x60 span 2 readable tabs; ultrawide fits 10 in 1 tab (3x4 -> 85x23).
        d10 = herdr.plan_layout(10, 240, 60)
        self.assertEqual(d10.kind, "tab_grid")
        self.assertEqual(d10.tabs, 2)
        self.assertGreaterEqual(d10.cell_width, herdr.MIN_GRID_CELL_WIDTH)
        self.assertGreaterEqual(d10.cell_height, herdr.MIN_CELL_HEIGHT)
        uw10 = herdr.plan_layout(10, 340, 70)
        self.assertEqual(uw10.kind, "tab_grid")
        self.assertEqual((uw10.tabs, uw10.rows, uw10.cols), (1, 3, 4))
        self.assertGreaterEqual(uw10.cell_width, herdr.MIN_GRID_CELL_WIDTH)
        self.assertGreaterEqual(uw10.cell_height, herdr.MIN_CELL_HEIGHT)

    def test_wide_short_terminal_210x14_switches_to_horizontal_tab_grids(self):
        p1 = herdr.plan_layout(1, 210, 14)
        self.assertEqual(p1.kind, "side_column")
        p2 = herdr.plan_layout(2, 210, 14)
        self.assertEqual(p2.kind, "tab_grid")
        self.assertEqual((p2.tabs, p2.rows, p2.cols), (1, 1, 2))
        self.assertEqual((p2.cell_width, p2.cell_height), (105, 14))
        p3 = herdr.plan_layout(3, 210, 14)
        self.assertEqual(p3.kind, "tab_grid")
        self.assertEqual((p3.tabs, p3.rows, p3.cols), (2, 1, 2))
        self.assertEqual(herdr.plan_layout(9, 210, 14).kind, "headless")


class TestTwoPhasePlacement(unittest.TestCase):
    CTX = {
        "pane": "p-caller",
        "socket": "/fixture/herdr.sock",
        "session": "verified",
        "terminal_id": "term_abc123",
    }

    def test_side_column_creates_all_panes_before_first_pane_run(self):
        calls: list[tuple[str, ...]] = []
        seq = 0

        def fake(*args, **_):
            nonlocal seq
            calls.append(args)
            if args[:2] == ("pane", "get"):
                return {"pane": {"pane_id": "p-caller", "terminal_id": "term_abc123", "workspace_id": "ws_1"}}
            if args[:2] == ("pane", "layout"):
                return {"layout": {"area": {"width": 240, "height": 60}}}
            if args[:2] == ("pane", "split"):
                seq += 1
                self.assertIn("--env", args)
                self.assertIn("XCHECK_LANE=1", args)
                return {"pane": {"pane_id": f"p-{seq}"}}
            return {}

        created: dict[str, str] = {}
        with patch.object(herdr, "_herdr", side_effect=fake):
            warnings = herdr.place(
                self.CTX, ["lane-1", "lane-2", "lane-3"], "/tmp/work",
                lambda lane: f"run-{lane}",
                lambda lane, pane: created.update({lane: pane}),
            )
        self.assertEqual(warnings, [])
        self.assertEqual(len(created), 3)
        split_indices = [i for i, c in enumerate(calls) if c[:2] == ("pane", "split")]
        run_indices = [i for i, c in enumerate(calls) if c[:2] == ("pane", "run")]
        rename_indices = [i for i, c in enumerate(calls) if c[:2] == ("pane", "rename")]
        self.assertEqual(len(split_indices), 3)
        self.assertEqual(len(run_indices), 3)
        self.assertLess(max(split_indices), min(run_indices), calls)
        # Every lane runs before its rename.
        for r_i, n_i in zip(run_indices, rename_indices):
            self.assertLess(r_i, n_i)

    def test_tab_grid_creates_exact_n_panes_with_zero_empty_panes_and_workspace_binding(self):
        for n in (4, 5, 6, 7, 9):
            with self.subTest(n=n):
                calls: list[tuple[str, ...]] = []
                seq = 0

                def fake(*args, **_):
                    nonlocal seq
                    calls.append(args)
                    if args[:2] == ("pane", "get"):
                        return {"pane": {"pane_id": "p-caller", "terminal_id": "term_abc123", "workspace_id": "ws_9"}}
                    if args[:2] == ("pane", "layout"):
                        return {"layout": {"area": {"width": 240, "height": 60}}}
                    if args[:2] == ("tab", "create"):
                        seq += 1
                        self.assertIn("--workspace", args)
                        self.assertIn("ws_9", args)
                        self.assertIn("--env", args)
                        self.assertIn("XCHECK_LANE=1", args)
                        self.assertIn("--no-focus", args)
                        return {"root_pane": {"pane_id": f"p-{seq}"}}
                    if args[:2] == ("pane", "split"):
                        seq += 1
                        return {"pane": {"pane_id": f"p-{seq}"}}
                    return {}

                lanes = [f"lane-{i}" for i in range(1, n + 1)]
                created: dict[str, str] = {}
                with patch.object(herdr, "_herdr", side_effect=fake):
                    warnings = herdr.place(
                        self.CTX, lanes, "/tmp/work",
                        lambda lane: f"run-{lane}",
                        lambda lane, pane: created.update({lane: pane}),
                    )
                self.assertEqual(warnings, [])
                # Exactly n unique panes created: 1 tab root + (n - 1) splits, zero empty panes!
                self.assertEqual(len(created), n)
                self.assertEqual(len(set(created.values())), n)
                create_ops = [i for i, c in enumerate(calls) if c[:2] in (("tab", "create"), ("pane", "split"))]
                run_ops = [i for i, c in enumerate(calls) if c[:2] == ("pane", "run")]
                self.assertEqual(len(create_ops), n)
                self.assertEqual(len(run_ops), n)
                self.assertLess(max(create_ops), min(run_ops))

    def test_multi_tab_grid_creates_exact_n_panes_across_balanced_tabs_before_first_run(self):
        for n, expected_tabs in ((7, 2), (10, 2), (12, 2), (15, 3)):
            with self.subTest(n=n):
                calls: list[tuple[str, ...]] = []
                tab_labels: list[str] = []
                seq = 0

                def fake(*args, **_):
                    nonlocal seq
                    calls.append(args)
                    if args[:2] == ("pane", "get"):
                        return {"pane": {"pane_id": "p-caller", "terminal_id": "term_abc123", "workspace_id": "ws_2"}}
                    if args[:2] == ("pane", "layout"):
                        return {"layout": {"area": {"width": 206, "height": 59}}}
                    if args[:2] == ("tab", "create"):
                        seq += 1
                        if "--label" in args:
                            tab_labels.append(args[args.index("--label") + 1])
                        return {"root_pane": {"pane_id": f"p-{seq}"}}
                    if args[:2] == ("pane", "split"):
                        seq += 1
                        return {"pane": {"pane_id": f"p-{seq}"}}
                    return {}

                lanes = [f"lane-{i}" for i in range(1, n + 1)]
                created: dict[str, str] = {}
                with patch.object(herdr, "_herdr", side_effect=fake):
                    warnings = herdr.place(
                        self.CTX, lanes, "/tmp/work",
                        lambda lane: f"run-{lane}",
                        lambda lane, pane: created.update({lane: pane}),
                    )
                self.assertEqual(warnings, [])
                self.assertEqual(len(created), n)
                self.assertEqual(len(set(created.values())), n)
                self.assertEqual(len(tab_labels), expected_tabs)
                for idx, label in enumerate(tab_labels, start=1):
                    self.assertIn(f"{idx}/{expected_tabs}:", label)
                create_ops = [i for i, c in enumerate(calls) if c[:2] in (("tab", "create"), ("pane", "split"))]
                run_ops = [i for i, c in enumerate(calls) if c[:2] == ("pane", "run")]
                self.assertEqual(len(create_ops), n)
                self.assertEqual(len(run_ops), n)
                self.assertLess(max(create_ops), min(run_ops))

    def test_auto_mode_fallback_records_and_prints_reason(self):
        import io
        from contextlib import redirect_stdout
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "fallback"
            base.mkdir()
            (base / "PACKET.md").write_text("# R\nProof target: evidence/t.txt\n", encoding="utf-8")
            (base / "PROMPT.md").write_text("RESULT_REQUIRE: VERDICT\n", encoding="utf-8")
            (base / "evidence").mkdir()
            (base / "evidence" / "t.txt").write_text("TOK\n", encoding="utf-8")
            reason = "pane p1 layout is 80 by 24; placement needs at least 100 by 14"
            buf = io.StringIO()
            with patch.object(runmod, "ROOT", root), \
                    patch.object(runmod.herdr, "resolve_caller", return_value=(None, reason)), \
                    patch.object(runmod.subprocess, "Popen", side_effect=OSError("no-spawn")), \
                    patch.object(runmod, "_wait", return_value=0), \
                    redirect_stdout(buf):
                rc = runmod.start(base, [Lane("codex", "gpt-6.3-astra", "low")], "auto", "other",
                                  False, None, None, set(), True)
            self.assertEqual(rc, 0)
            self.assertIn("HERDR FALLBACK TO HEADLESS", buf.getvalue())
            self.assertIn(reason, buf.getvalue())
            saved = json.loads((base / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["mode"], "headless")
            self.assertEqual(saved["herdr_fallback"], reason)

    def test_verify_live_binding_fails_closed_on_terminal_drift_or_missing_pane(self):
        with patch.object(herdr, "_herdr", return_value={"pane": {"pane_id": "p-caller", "terminal_id": "term_OTHER"}}):
            with self.assertRaisesRegex(herdr.HerdrError, "drifted"):
                herdr.verify_live_binding(self.CTX)
        with patch.object(herdr, "_herdr", side_effect=herdr.HerdrError("pane not found")):
            with self.assertRaises(herdr.HerdrError):
                herdr.place(self.CTX, ["lane-1"], "/tmp/work", lambda l: l, lambda *_: None)

    def test_pane_run_timeout_is_uncertain_and_only_closes_unattempted_later_panes(self):
        seq = 0
        closed: list[str] = []

        def fake(*args, **_):
            nonlocal seq
            if args[:2] == ("pane", "split"):
                seq += 1
                return {"pane": {"pane_id": f"p-{seq}"}}
            if args[:2] == ("pane", "run"):
                if "run-lane-2" in args[3]:
                    raise herdr.HerdrTimeoutError("herdr pane run: timed out")
                return {}
            if args[:2] == ("pane", "close"):
                closed.append(args[2])
                return {}
            return {}

        created: dict[str, str] = {}
        with patch.object(herdr, "_herdr", side_effect=fake):
            with self.assertRaises(herdr.HerdrPlacementError) as cm:
                herdr.place(
                    {"pane": "host"}, ["lane-1", "lane-2", "lane-3"], "/tmp/work",
                    lambda lane: f"run-{lane}",
                    lambda lane, pane: created.update({lane: pane}),
                )
        self.assertEqual(cm.exception.lane, "lane-2")
        self.assertIsNone(cm.exception.launched)
        # lane-1 already ran, lane-2 is uncertain (NEVER closed!), lane-3 was never attempted (closed & settled).
        self.assertEqual(cm.exception.unlaunched_lanes, ("lane-3",))

        settled: dict[str, tuple[str, str]] = {}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            class FakeRun:
                panes = dict(created)
                herdr = {"socket": "/fixture/herdr.sock", "session": "verified"}

                def lane_dir(self, name):
                    p = root / name
                    p.mkdir(parents=True, exist_ok=True)
                    return p

            with patch.object(herdr, "_herdr", side_effect=fake), \
                    patch.object(runmod, "_write_exit", side_effect=lambda r, n, s, m: settled.update({n: (s, m)})):
                runmod.settle_placement_failure(FakeRun(), cm.exception)
        self.assertEqual(closed, [created["lane-3"]])
        self.assertNotIn(created["lane-2"], closed)
        self.assertEqual(set(settled), {"lane-3"})

    def test_close_unlaunched_orphan_refuses_locked_or_launched_or_settled_lanes(self):
        closed: list[tuple[str, ...]] = []

        def fake(*args, **_):
            closed.append(args)
            return {}

        with tempfile.TemporaryDirectory() as tmp, patch.object(herdr, "_herdr", side_effect=fake):
            base = Path(tmp)
            # 1) Locked `alive` file -> refuse!
            d_locked = base / "locked"
            d_locked.mkdir()
            with hold_life(d_locked / "alive"):
                self.assertFalse(herdr.close_unlaunched_orphan("p-1", d_locked, self.CTX))
            self.assertEqual(closed, [])

            # 2) `launched.json` present -> refuse!
            d_launched = base / "launched"
            d_launched.mkdir()
            (d_launched / "launched.json").write_text('{"pid": 123}', encoding="utf-8")
            self.assertFalse(herdr.close_unlaunched_orphan("p-2", d_launched, self.CTX))
            self.assertEqual(closed, [])

            # 3) `exit.json` present -> refuse!
            d_exit = base / "exited"
            d_exit.mkdir()
            (d_exit / "exit.json").write_text('{"status": "done"}', encoding="utf-8")
            self.assertFalse(herdr.close_unlaunched_orphan("p-3", d_exit, self.CTX))
            self.assertEqual(closed, [])

            # 4) Truly unlaunched, unlocked, no launched.json, no exit.json -> closes with positional pane id!
            d_orphan = base / "orphan"
            d_orphan.mkdir()
            self.assertTrue(herdr.close_unlaunched_orphan("p-4", d_orphan, self.CTX))
            self.assertEqual(closed, [("pane", "close", "p-4")])


class TestCleanLaunchEnvironment(unittest.TestCase):
    def test_clean_shell_command_uses_env_i_and_never_embeds_secret_literals(self):
        dirty_env = {
            "PATH": "/usr/bin:/bin",
            "HOME": "/home/tester",
            "TERM": "xterm-256color",
            "XCHECK_ROOT": "/tmp/xcheck-test",
            "XCHECK_CODEX_SECRET": "must-strip",
            "HERDR_SOCKET_PATH": "/tmp/real-herdr.sock",
            "HERDR_PANE_ID": "p-caller",
            "CLAUDE_CONFIG_DIR": "/tmp/claude-alt",
            "ANTHROPIC_API_KEY": "sk-ant-super-secret",
            "OPENAI_API_KEY": "sk-openai-secret",
            "ZAI_API_KEY": "zai-secret-value-123",
            "ZHIPU_API_KEY": "zhipu-secret-value-456",
            "HTTP_PROXY": "http://127.0.0.1:8888",
        }
        codex_lane = Lane("codex", "gpt-6.2-sol", "high")
        cmd_codex = herdr.clean_shell_command(["/usr/bin/python3", "-I", "/bin/xcheck", "lane"], env=dirty_env, lane=codex_lane)
        tokens = shlex.split(cmd_codex)
        self.assertEqual(tokens[:2], ["/usr/bin/env", "-i"])
        self.assertIn(f"HERDR_SOCKET_PATH={environment.NO_HERDR}", tokens)
        self.assertIn("XCHECK_LANE=1", tokens)
        self.assertIn("PATH=/usr/bin:/bin", tokens)
        self.assertIn("XCHECK_ROOT=/tmp/xcheck-test", tokens)
        for forbidden in ("sk-ant-super-secret", "sk-openai-secret", "zai-secret-value-123",
                          "zhipu-secret-value-456", "CLAUDE_CONFIG_DIR", "HERDR_PANE_ID",
                          "HTTP_PROXY", "XCHECK_CODEX_SECRET", "real-herdr.sock"):
            self.assertNotIn(forbidden, cmd_codex)

        # OpenCode Z.ai lane forwards only variable names via POSIX shell expansion (zero secret literals!)
        zai_lane = Lane("opencode", "zai-coding-plan/glm-5", "")
        cmd_zai = herdr.clean_shell_command(["/usr/bin/python3", "/bin/xcheck", "lane"], env=dirty_env, lane=zai_lane)
        self.assertNotIn("zai-secret-value-123", cmd_zai)
        self.assertNotIn("zhipu-secret-value-456", cmd_zai)
        self.assertIn('${ZAI_API_KEY:+"ZAI_API_KEY=$ZAI_API_KEY"}', cmd_zai)
        self.assertIn('${ZHIPU_API_KEY:+"ZHIPU_API_KEY=$ZHIPU_API_KEY"}', cmd_zai)

    def test_write_lane_launcher_stays_under_max_canon_even_with_huge_path(self):
        huge_path = ":".join(f"/opt/tool-{i:03d}/bin" for i in range(120))
        self.assertGreater(len(huge_path), 1024)
        dirty_env = {
            "PATH": huge_path,
            "HOME": "/home/tester",
            "CAFFEINE_INFERENCE_API_KEY": "caffeine-secret-999",
            "OPENAI_API_KEY": "openai-secret-999",
        }
        caffeine_lane = Lane("opencode", "caffeine/router", "")
        with tempfile.TemporaryDirectory() as tmp:
            lane_dir = Path(tmp) / "lanes" / "opencode-caffeine-router"
            cmd = herdr.write_lane_launcher(
                lane_dir,
                ["/usr/bin/python3", "-c", "import os; print(os.environ.get('CAFFEINE_INFERENCE_API_KEY', ''))"],
                env=dirty_env,
                lane=caffeine_lane,
            )
            self.assertLess(len("exec " + cmd), 1024)
            script = lane_dir / "launch.sh"
            self.assertTrue(script.is_file())
            self.assertEqual(script.stat().st_mode & 0o777, 0o700)
            body = script.read_text(encoding="utf-8")
            self.assertNotIn("caffeine-secret-999", body)
            self.assertNotIn("openai-secret-999", body)
            self.assertIn('${CAFFEINE_INFERENCE_API_KEY:+"CAFFEINE_INFERENCE_API_KEY=$CAFFEINE_INFERENCE_API_KEY"}', body)
            proc = subprocess.run(
                ["/bin/sh", "-c", "exec " + cmd],
                env={"CAFFEINE_INFERENCE_API_KEY": "forwarded-live-val", "OPENAI_API_KEY": "must-drop"},
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(proc.stdout.strip(), "forwarded-live-val")

    def test_scrub_runner_env_in_place_protects_runner_and_keeps_only_lane_keys(self):
        env = {
            "PATH": "/usr/bin:/bin",
            "XCHECK_ROOT": "/tmp/xcheck-test",
            "HERDR_PANE_ID": "p-1",
            "HERDR_SOCKET_PATH": "/tmp/live.sock",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "HTTP_PROXY": "http://127.0.0.1:9999",
            "ANTHROPIC_API_KEY": "sk-ant",
            "ZAI_API_KEY": "zai-tok",
            "ZHIPU_API_KEY": "zhipu-tok",
            "OPENROUTER_API_KEY": "or-tok",
        }
        # For a Claude lane: all *_API_KEY and orchestrator vars are scrubbed.
        env_claude = dict(env)
        environment.scrub_runner_env(Lane("claude", "claude-opus-5-5", "high"), env_claude)
        self.assertEqual(env_claude["HERDR_SOCKET_PATH"], environment.NO_HERDR)
        self.assertEqual(env_claude["XCHECK_LANE"], "1")
        self.assertEqual(env_claude["XCHECK_ROOT"], "/tmp/xcheck-test")
        for gone in ("HERDR_PANE_ID", "CLAUDE_CODE_USE_BEDROCK", "HTTP_PROXY",
                     "ANTHROPIC_API_KEY", "ZAI_API_KEY", "ZHIPU_API_KEY", "OPENROUTER_API_KEY"):
            self.assertNotIn(gone, env_claude)

        # For an OpenCode Z.ai lane: ONLY ZAI_API_KEY & ZHIPU_API_KEY survive; unrelated keys still vanish.
        env_zai = dict(env)
        environment.scrub_runner_env(Lane("opencode", "zai-coding-plan/glm-5", ""), env_zai)
        self.assertEqual(env_zai["ZAI_API_KEY"], "zai-tok")
        self.assertEqual(env_zai["ZHIPU_API_KEY"], "zhipu-tok")
        self.assertNotIn("ANTHROPIC_API_KEY", env_zai)
        self.assertNotIn("OPENROUTER_API_KEY", env_zai)

    def test_run_lane_writes_launched_json_and_scrubs_process_env(self):
        from xcheck import files, lane as lanemod, validate
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "run"
            base.mkdir()
            (base / "PACKET.md").write_text("# R\nProof target: evidence/t.txt\n", encoding="utf-8")
            (base / "PROMPT.md").write_text("RESULT_REQUIRE: VERDICT\n", encoding="utf-8")
            (base / "evidence").mkdir()
            (base / "evidence" / "t.txt").write_text("TOK\n", encoding="utf-8")
            contract = validate.preflight(base)
            peer = Lane("codex", "gpt-6.2-sol", "high")
            r = files.Run(
                base=base, lanes={peer.name: peer}, contract=contract,
                web=False, idle=0, cap=None, mode="headless", orch="other",
                started=files.now(), panes={}, herdr={}, blind=False,
            )
            r.lane_dir(peer.name).mkdir(parents=True)
            r.save()

            seen_env: dict[str, str] = {}

            def fake_run_lane(run_obj, name, outcome):
                seen_env.update(os.environ)
                self.assertTrue((run_obj.lane_dir(name) / "launched.json").is_file())
                return 0

            with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-secret", "HERDR_PANE_ID": "p-99"}), \
                    patch.object(lanemod, "_run_lane", side_effect=fake_run_lane):
                rc = lanemod.run_lane(base, peer.name)
            self.assertEqual(rc, 0)
            self.assertNotIn("ANTHROPIC_API_KEY", seen_env)
            self.assertNotIn("HERDR_PANE_ID", seen_env)
            self.assertEqual(seen_env.get("HERDR_SOCKET_PATH"), environment.NO_HERDR)
            self.assertEqual(seen_env.get("XCHECK_LANE"), "1")
            meta = json.loads((r.lane_dir(peer.name) / "launched.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["lane"], peer.name)
            self.assertEqual(meta["pid"], os.getpid())


if __name__ == "__main__":
    unittest.main()
