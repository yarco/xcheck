"""Unit and end-to-end regressions for fail-closed pre-launch packet validation."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import test_xcheck as support
from xcheck import adapters, run, validate


def _stage(base: Path, packet: str | None = None, *, with_evidence: bool = True) -> None:
    base.mkdir(parents=True, exist_ok=True)
    if with_evidence:
        (base / "evidence").mkdir(exist_ok=True)
        (base / "evidence" / "manifest-tail.txt").write_text(f"tail\n{support.TOKEN}\n", encoding="utf-8")
    (base / "PACKET.md").write_text(
        packet if packet is not None else "# Review\nProof target: evidence/manifest-tail.txt\n",
        encoding="utf-8",
    )
    (base / "PROMPT.md").write_text("1) VERDICT\nRESULT_REQUIRE: VERDICT\n", encoding="utf-8")


class PacketPreflightUnit(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="xcheck-preflight-unit-"))
        self.addCleanup(shutil.rmtree, self.base, True)

    def test_unexpected_sibling_directories_are_refused(self):
        for folder in ("sources", "files", "diffs"):
            with self.subTest(folder=folder):
                base = self.base / folder
                _stage(base)
                (base / folder).mkdir()
                (base / folder / "app.py").write_text("x = 1\n", encoding="utf-8")
                with self.assertRaisesRegex(validate.PacketError, rf"unexpected entries.*{folder}/.*evidence/"):
                    validate.preflight(base)

    def test_unexpected_sibling_files_and_truncation(self):
        _stage(self.base)
        for name in ("notes.md", "patch.diff", "CONSENSUS.md", "STATUS.md", "extra1.txt", "extra2.txt"):
            (self.base / name).write_text("x\n", encoding="utf-8")
        with self.assertRaisesRegex(validate.PacketError, r"unexpected entries.*\(\+1 more\)"):
            validate.preflight(self.base)

    def test_non_directory_evidence_is_refused(self):
        _stage(self.base, packet=f"# Minimal\nProof target: PACKET.md\n{support.TOKEN}\n", with_evidence=False)
        (self.base / "evidence").write_text("not a directory\n", encoding="utf-8")
        with self.assertRaisesRegex(validate.PacketError, "evidence in BASE must be a directory"):
            validate.preflight(self.base)

    def test_supervisor_log_allowed_only_for_prelaunch_base_and_as_regular_file(self):
        _stage(self.base)
        log = self.base / "supervisor.log"
        log.write_text("prior refused attempt\n", encoding="utf-8")
        self.assertEqual(validate.preflight(self.base).token, support.TOKEN)
        with self.assertRaisesRegex(validate.PacketError, r"unexpected entries.*supervisor\.log"):
            validate.preflight(self.base, allow_runtime=False)
        log.unlink()
        log.mkdir()
        with self.assertRaisesRegex(validate.PacketError, r"unexpected entries.*supervisor\.log/"):
            validate.preflight(self.base)

    def test_symlinks_in_base_are_refused(self):
        _stage(self.base)
        (self.base / "supervisor.log").symlink_to("/etc/hosts")
        with self.assertRaisesRegex(validate.PacketError, r"symlinks.*supervisor\.log"):
            validate.preflight(self.base)

    def test_bad_proof_targets_are_refused(self):
        cases = (
            ("evidence/missing-tail.txt", "existing file inside BASE"),
            ("evidence", "existing file inside BASE"),
            ("evidence/", "file path, not a directory"),
            ("evidence/manifest-tail.txt/", "file path, not a directory"),
            ("evidence/subdir", "existing file inside BASE"),
            ("sources/manifest-tail.txt", "not staged"),
            ("evidence/../PACKET.md", r"\.\."),
            ("sources/../evidence/manifest-tail.txt", r"\.\."),
            ("../../etc/hosts", "inside BASE"),
        )
        for index, (target, pattern) in enumerate(cases):
            with self.subTest(target=target):
                base = self.base / f"pt-{index}"
                _stage(base, packet=f"# Task\nProof target: {target}\n")
                (base / "evidence" / "subdir").mkdir()
                with self.assertRaisesRegex(validate.PacketError, pattern):
                    validate.preflight(base)

    def test_valid_proof_target_variants_pass(self):
        _stage(self.base, packet="# Task\nProof target: ./evidence/manifest-tail.txt\n")
        contract = validate.preflight(self.base)
        self.assertEqual((contract.proof_target, contract.token), ("./evidence/manifest-tail.txt", support.TOKEN))

    def test_packet_references_outside_snapshot_are_refused(self):
        cases = (
            ("Review ./sources/app.py for defects.", r"\./sources/app\.py"),
            ("All diffs live in ./sources/.", r"\./sources/"),
            ("Inspect `./sources/diff.patch:10-20` first.", r"\./sources/diff\.patch"),
            ("Compare with ../other-review/design.md.", r"\.\./other-review/design\.md"),
            ("See `../secret.txt`.", r"\.\./secret\.txt"),
            ("Read [the diff](./sources/changes.diff).", r"\./sources/changes\.diff"),
            ("Read [the diff](sources/changes.diff).", r"sources/changes\.diff"),
            ("See [notes](notes.md \"Notes\").", r"notes\.md"),
            ("[ref]: ./sources/ref.py\nSee [ref].", r"\./sources/ref\.py"),
            ("Check evidence/../sources/app.py.", r"evidence/\.\./sources/app\.py"),
            ("Check sources/../evidence/manifest-tail.txt.", r"sources/\.\./evidence/manifest-tail\.txt"),
        )
        for index, (body, pattern) in enumerate(cases):
            with self.subTest(body=body):
                base = self.base / f"out-{index}"
                _stage(base, packet=f"# Task\n{body}\nProof target: evidence/manifest-tail.txt\n")
                with self.assertRaisesRegex(validate.PacketError, rf"outside the snapshotted packet.*{pattern}"):
                    validate.preflight(base)

    def test_packet_missing_evidence_references_are_refused(self):
        cases = (
            ("Review evidence/missing.py carefully.", r"evidence/missing\.py"),
            ("Inspect `evidence/sub/missing.py:42-80`.", r"evidence/sub/missing\.py"),
            ("Inspect `./evidence/missing.py#L12`.", r"\./evidence/missing\.py"),
            ("See [code](evidence/missing.py \"Code\").", r"evidence/missing\.py"),
            ("[c]: evidence/missing.py\nSee [c].", r"evidence/missing\.py"),
            ("Check directory evidence/missing-dir/.", r"evidence/missing-dir/"),
            ("Wrong slash on file: evidence/app.py/.", r"evidence/app\.py/"),
            ("|file|\n|evidence/missing.py|", r"evidence/missing\.py"),
            ("Check **evidence/missing.py** and *evidence/other.py*.", r"evidence/missing\.py, evidence/other\.py"),
            ("Check evidence/no-dir/../app.py.", r"evidence/no-dir/\.\./app\.py"),
        )
        for index, (body, pattern) in enumerate(cases):
            with self.subTest(body=body):
                base = self.base / f"miss-{index}"
                _stage(base, packet=f"# Task\n{body}\nProof target: evidence/manifest-tail.txt\n")
                (base / "evidence" / "app.py").write_text("ok = True\n", encoding="utf-8")
                with self.assertRaisesRegex(validate.PacketError, rf"missing staged paths under evidence/.*{pattern}"):
                    validate.preflight(base)

    def test_missing_evidence_dir_referenced_in_packet_is_refused(self):
        packet = f"# Task\nSee evidence/ for files.\nProof target: PACKET.md\n{support.TOKEN}\n"
        _stage(self.base, packet=packet, with_evidence=False)
        with self.assertRaisesRegex(validate.PacketError, r"missing staged paths under evidence/.*evidence/"):
            validate.preflight(self.base)

    def test_both_outside_and_missing_references_reported_together(self):
        packet = (
            "# Task\n"
            "See ./sources/app.py and evidence/missing.py.\n"
            "Proof target: evidence/manifest-tail.txt\n"
        )
        _stage(self.base, packet=packet)
        with self.assertRaises(validate.PacketError) as ctx:
            validate.preflight(self.base)
        msg = str(ctx.exception)
        self.assertIn("./sources/app.py", msg)
        self.assertIn("evidence/missing.py", msg)

    def test_valid_rich_packet_has_zero_false_positives(self):
        (self.base / "evidence" / "src").mkdir(parents=True)
        (self.base / "evidence" / "sub").mkdir(parents=True)
        (self.base / "evidence" / "src" / "app.py").write_text("def f(): return 1\n", encoding="utf-8")
        (self.base / "evidence" / "my file.txt").write_text("space\n", encoding="utf-8")
        (self.base / "evidence" / "item(1).txt").write_text("parens\n", encoding="utf-8")
        packet = (
            "# Code Review\n\n"
            "The operator convened this review. evidence/ contains the staged files.\n"
            "Inspect `evidence/src/app.py:1-10`, `./evidence/src/app.py#L1`, **evidence/src/app.py**,\n"
            "_evidence/src/app.py_, `evidence/item(1).txt`, `evidence/src/`, `evidence/src`,\n"
            "evidence/sub/../src/app.py, `./PACKET.md`, and `./PROMPT.md`.\n"
            "Links: [app](evidence/src/app.py#L1 \"App\"), [spaced](evidence/my%20file.txt),\n"
            "[angle](<evidence/my file.txt>), [packet](PACKET.md#code-review), [prompt](./PROMPT.md),\n"
            "[web](https://example.com/sources/missing.py), [sec](#code-review),\n"
            "[api](/v1/models), [mail](mailto:ops@example.com).\n\n"
            "| File | Role |\n"
            "|---|---|\n"
            "|evidence/src/app.py|target|\n\n"
            "Plain prose repo paths and non-links: review src/app.py, bin/xcheck, preferences.py,\n"
            "read/write, foo/evidence/bar.py, non-evidence/bar.py, List[str](items),\n"
            "[BUG](src/app.py fails on empty input), [ver](v1.0), bare `evidence` word.\n"
            "URLs: https://example.com/evidence/missing.py and http://localhost:8080/./sources/a.py.\n"
            "Placeholders and globs: `evidence/...`, `./sources/...`, `./...`, `./`, `../`, ../. ,\n"
            "`evidence/<repo-path>`, `evidence/*.py`, `evidence/sub/*`, `evidence/sub/**`, `evidence/{a,b}`.\n"
            "Inline code snippets: `import { x } from './missing'`, `require('../config')`,\n"
            "`go test ./...`, `python3 ./scripts/check.py --strict`, `./run.sh --flag`, `./fn()`.\n\n"
            "```bash\n"
            "./sources/not-a-packet-ref.sh\n"
            "cat ../outside/ignored.txt evidence/nonexistent.py\n"
            "```\n\n"
            "````markdown\n"
            "```text\n"
            "./sources/nested-fence.py\n"
            "```\n"
            "See [link](sources/inside-4tick.py) and evidence/inside-4tick.py\n"
            "````\n\n"
            "~~~python\n"
            "path = './sources/tilde-fence.py'\n"
            "~~~\n\n"
            "> ```sh\n"
            "> ./sources/quoted-fence.sh\n"
            "> ```\n\n"
            "Proof target: evidence/manifest-tail.txt\n"
        )
        _stage(self.base, packet=packet)
        contract = validate.preflight(self.base)
        self.assertEqual(contract.token, support.TOKEN)

    def test_minimal_packet_without_evidence_dir_passes(self):
        packet = f"# Text-only review\nEvaluate the inline design below.\nProof target: PACKET.md\n{support.TOKEN}\n"
        _stage(self.base, packet=packet, with_evidence=False)
        contract = validate.preflight(self.base)
        self.assertEqual((contract.proof_target, contract.token), ("PACKET.md", support.TOKEN))


class PacketPreflightEndToEnd(unittest.TestCase):
    """End-to-end CLI checks verifying exit 2 before any lane admission or spend."""

    setUp = support.EndToEnd.setUp
    xcheck = support.EndToEnd.xcheck

    def _run_two_lanes(self):
        return self.xcheck(
            "run", "--base", str(self.base), "--orch", "other",
            "--lanes", "codex:gpt-6.2-sol:high,claude:claude-opus-5-5:high",
            "--mode", "headless", "--skip-capacity",
        )

    def _assert_not_launched(self):
        self.assertFalse((self.base / ".launched").exists())
        self.assertFalse((self.base / ".packet").exists())
        self.assertFalse((self.base / "run.json").exists())
        self.assertFalse((self.base / "lanes").exists())
        self.assertFalse((self.base / "STATUS.json").exists())

    def test_sources_dir_refused_before_spend_and_base_works_after_fix(self):
        (self.base / "sources").mkdir()
        (self.base / "sources" / "app.py").write_text("def ok(): return True\n", encoding="utf-8")
        (self.base / "PACKET.md").write_text(
            "# Review\nInspect ./sources/app.py.\nProof target: evidence/manifest-tail.txt\n",
            encoding="utf-8",
        )
        refused = self._run_two_lanes()
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn("sources/", refused.stderr)
        self.assertIn("evidence/", refused.stderr)
        self._assert_not_launched()

        # Move sources/ into evidence/ and fix PACKET.md; supervisor.log from the
        # refused attempt remains in BASE and must not block the repaired launch.
        self.assertTrue((self.base / "supervisor.log").is_file())
        shutil.move(str(self.base / "sources" / "app.py"), str(self.base / "evidence" / "app.py"))
        (self.base / "sources").rmdir()
        (self.base / "PACKET.md").write_text(
            "# Review\nInspect evidence/app.py.\nProof target: evidence/manifest-tail.txt\n",
            encoding="utf-8",
        )
        ok = self._run_two_lanes()
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        status = json.loads((self.base / "STATUS.json").read_text())
        self.assertEqual({r["status"] for r in status["lanes"]}, {"answered"}, status)
        self.assertEqual({r["status"] for r in status["blind"]["reviews"]}, {"done"}, status)
        work = support.workpath(self.root, self.base, adapters.parse_lane("codex:gpt-6.2-sol:high"))
        self.assertEqual((work / "evidence" / "app.py").read_text(encoding="utf-8"), "def ok(): return True\n")

    def test_missing_evidence_ref_refused_before_spend(self):
        (self.base / "PACKET.md").write_text(
            "# Review\nInspect `evidence/missing.py`.\nProof target: evidence/manifest-tail.txt\n",
            encoding="utf-8",
        )
        # Omit --skip-capacity to verify preflight refuses before capacity/admission checks.
        refused = self.xcheck(
            "run", "--base", str(self.base), "--orch", "other",
            "--lanes", "codex:gpt-6.2-sol:high,agy:gemini-4-hydrogen:high",
            "--mode", "headless", capacity="reserve-low",
        )
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn("evidence/missing.py", refused.stderr)
        self.assertFalse((self.base / "agy-rotation.json").exists())
        self._assert_not_launched()

    def test_outside_packet_ref_without_sibling_dir_refused_before_spend(self):
        (self.base / "PACKET.md").write_text(
            "# Review\nInspect ./sources/diff.patch.\nProof target: evidence/manifest-tail.txt\n",
            encoding="utf-8",
        )
        refused = self._run_two_lanes()
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn("./sources/diff.patch", refused.stderr)
        self._assert_not_launched()

    def test_bad_proof_target_refused_before_spend(self):
        for target, expected in (
            ("sources/manifest-tail.txt", "not staged"),
            ("evidence/missing-tail.txt", "existing file inside BASE"),
            ("evidence/../PACKET.md", ".."),
        ):
            with self.subTest(target=target):
                base = support.EndToEnd.second_base(self)
                (base / "PACKET.md").write_text(f"# Review\nProof target: {target}\n", encoding="utf-8")
                refused = self.xcheck(
                    "run", "--base", str(base), "--orch", "other",
                    "--lanes", "codex:gpt-6.2-sol:high", "--mode", "headless", "--skip-capacity",
                )
                self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                self.assertIn(expected, refused.stderr)
                self.assertFalse((base / ".launched").exists())
                self.assertFalse((base / "lanes").exists())
                self.assertFalse((base / "run.json").exists())

    def test_valid_evidence_packet_with_code_and_urls_runs_cleanly(self):
        (self.base / "evidence" / "pkg").mkdir(parents=True)
        (self.base / "evidence" / "pkg" / "mod.py").write_text("VALUE = 42\n", encoding="utf-8")
        (self.base / "PACKET.md").write_text(
            "# Review\n"
            "The operator convened this review. evidence/ holds the staged files.\n"
            "Review `evidence/pkg/mod.py:1` (repo path `pkg/mod.py`) against https://example.com/evidence/spec.\n"
            "Inline snippet: `python3 ./scripts/demo.py --dry-run`.\n"
            "```sh\n"
            "./sources/example.sh\n"
            "```\n"
            "Proof target: evidence/manifest-tail.txt\n",
            encoding="utf-8",
        )
        ok = self._run_two_lanes()
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        status = json.loads((self.base / "STATUS.json").read_text())
        self.assertEqual({r["status"] for r in status["lanes"]}, {"answered"}, status)
        self.assertEqual({r["status"] for r in status["blind"]["reviews"]}, {"done"}, status)

    def test_direct_start_on_launched_base_reports_already_launched(self):
        ok = self._run_two_lanes()
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        with self.assertRaisesRegex(run.RunError, "already launched"):
            with support.patch.object(run, "ROOT", self.root):
                run.start(
                    self.base, [adapters.parse_lane("codex:gpt-6.2-sol:high")],
                    "headless", "other", False, None, None, set(), True,
                )

    def test_neutrality_lint_warns_without_blocking_launch(self):
        (self.base / "PACKET.md").write_text(
            "# Review\n"
            "The operator convened this review. evidence/ holds the staged files.\n"
            "Please confirm that our fix correctly handles overflow in evidence/manifest-tail.txt.\n"
            "Proof target: evidence/manifest-tail.txt\n",
            encoding="utf-8",
        )
        ok = self._run_two_lanes()
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("preflight neutrality warning", ok.stdout)
        self.assertIn("preflight neutrality warning", (self.base / "supervisor.log").read_text(encoding="utf-8"))


class NeutralityAndFindingsExtraction(unittest.TestCase):
    def test_neutrality_lint_flags_leading_prose_and_ignores_code(self):
        packet = (
            "# Audit\n"
            "Evaluate whether the state machine maintains its invariants under timeout.\n"
            "Please confirm that the lock is safe.\n"
            "Do you agree that this patch is obviously buggy?\n"
            "Inline code `confirm that obviously broken` must not warn.\n"
            "```md\n"
            "Please prove that our fix correctly handles everything.\n"
            "```\n"
        )
        warnings = validate.lint_packet_neutrality(packet)
        self.assertEqual(len(warnings), 3, warnings)
        self.assertTrue(any("line 3:" in w and "confirmational" in w for w in warnings))
        self.assertTrue(any("line 4:" in w and "agreement" in w for w in warnings))
        self.assertTrue(any("line 4:" in w and "presupposed" in w for w in warnings))
        self.assertFalse(any("line 5:" in w or "line 7:" in w for w in warnings))

    def test_neutral_packet_produces_zero_warnings(self):
        neutral = (
            "# Architecture review\n"
            "Inspect `evidence/mod.py` and identify any soundness bugs, edge cases, or missing tests.\n"
            "If you find no defects, explain what you verified and why.\n"
            "Proof target: evidence/manifest-tail.txt\n"
        )
        self.assertEqual(validate.lint_packet_neutrality(neutral), [])

    def test_extract_findings_supports_json_and_jsonl_and_ignores_malformed(self):
        text = (
            "### 1) VERDICT\nFindings below.\n\n"
            "```xcheck-findings\n"
            '[{"id": "F1", "severity": "P1", "location": "src/auth.py:42", '
            '"claim": "Missing nonce check", "evidence": "replay succeeds"}, '
            '{"severity": "low", "claim": ""}]\n'
            "```\n\n"
            "```xcheck-findings-jsonl\n"
            '{"id": "F2", "severity": "blocker", "location": "src/db.py:10", "claim": "SQL injection"}\n'
            "not valid json\n"
            '{"severity": "nit", "claim": "Unused import"}\n'
            "```\n"
        )
        findings = validate.extract_findings(text)
        self.assertEqual(len(findings), 3)
        self.assertEqual(findings[0], {
            "id": "F1", "severity": "high", "location": "src/auth.py:42",
            "claim": "Missing nonce check", "evidence": "replay succeeds",
        })
        self.assertEqual(findings[1]["severity"], "critical")
        self.assertEqual(findings[1]["claim"], "SQL injection")
        self.assertEqual(findings[2]["severity"], "info")
        self.assertEqual(validate.extract_findings("Plain prose review with no fences."), [])


if __name__ == "__main__":
    unittest.main()
