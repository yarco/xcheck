"""Focused unittest coverage for xcheck.debate_packet staging."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_xcheck  # establish the source checkout on sys.path
from xcheck import debate_packet, files, validate

TEMPLATE_TAIL = "MANIFEST_TAIL_TOKEN: dedicated-template-token"

P1 = {
    "id": "P1",
    "targets": [],
    "claim": "Dispatch in batches of 32 to amortize the fixed cost per call.",
    "evidence": "0.4 ms fixed setup cost per dispatch",
}
O1 = {
    "id": "O1",
    "targets": ["P1"],
    "claim": "At one arrival every 10 ms the first request waits 310 ms for the other 31.",
    "evidence": "310 ms calculated from the stated arrival rate",
}
R1 = {
    "id": "R1",
    "targets": ["O1", "P1"],
    "claim": "Flush at 32 requests or 10 ms after the oldest arrival, whichever comes first.",
    "evidence": "bounded oldest-entry timer caps queueing delay",
}


def make_template(root: Path, name: str = "tpl", *, prior_rulings: bool = False,
                  exchange: bool = False, proof_target: str = "evidence/manifest-tail.txt",
                  tail: str = TEMPLATE_TAIL + "\n") -> Path:
    """A clean unlaunched source template shaped like examples/stage_demo.py output."""
    packet = root / "templates" / name
    (packet / "evidence").mkdir(parents=True)
    (packet / "evidence" / "workload.md").write_text("one request every 10 ms\n", encoding="utf-8")
    (packet / "evidence" / "manifest-tail.txt").write_text(tail, encoding="utf-8")
    if prior_rulings:
        (packet / "evidence" / "prior-rulings.md").write_text("# Anonymized rulings\nround 1\n", encoding="utf-8")
    if exchange:
        (packet / "evidence" / "exchange.md").write_text("[]\n", encoding="utf-8")
    (packet / "PACKET.md").write_text(
        "The operator convened this debate. evidence/ holds the staged material.\n"
        "Answer the round task appended below in the standard answer format.\n"
        f"Proof target: {proof_target}\n",
        encoding="utf-8",
    )
    (packet / "PROMPT.md").write_text(
        "1) VERDICT: the decision and its most important reason.\n"
        "2) Findings, or \"None found\".\n"
        "RESULT_REQUIRE: VERDICT\n"
        "6) PROOF: <the exact last non-empty line of the proof target>\n"
        "RESULT_COMPLETE\n",
        encoding="utf-8",
    )
    return packet


def snapshot(path: Path) -> dict[str, bytes]:
    return {str(p.relative_to(path)): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()}


class DebatePacketStaging(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="xcheck-debate-unit-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        patcher = mock.patch.object(files, "ROOT", str(self.root / "runs"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.runs = self.root / "runs"
        self.packet = make_template(self.root)
        self.base = self.runs / "round-1"

    def test_round_one_stages_a_fresh_blind_packet(self):
        before = snapshot(self.packet)
        debate_packet.prepare(self.packet, self.base, [], [])
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), ["PACKET.md", "PROMPT.md", "evidence"])
        self.assertEqual(
            sorted(p.name for p in (self.base / "evidence").iterdir()), ["manifest-tail.txt", "workload.md"]
        )
        contract = validate.preflight(self.base)
        self.assertNotEqual(contract.token, TEMPLATE_TAIL)
        self.assertTrue(contract.token.startswith(debate_packet.TOKEN_PREFIX))
        self.assertEqual(
            (self.base / "evidence" / "manifest-tail.txt").read_text(encoding="utf-8"), contract.token + "\n"
        )
        head = (self.packet / "PACKET.md").read_text(encoding="utf-8")
        staged_packet = (self.base / "PACKET.md").read_text(encoding="utf-8")
        self.assertTrue(staged_packet.startswith(head))
        self.assertIn(debate_packet.marker(1), staged_packet)
        self.assertIn("Debate round 1 of 3", staged_packet)
        self.assertNotIn("exchange.md", staged_packet)
        self.assertEqual((self.base / "PROMPT.md").read_bytes(), (self.packet / "PROMPT.md").read_bytes())
        self.assertEqual(
            (self.base / "evidence" / "workload.md").read_bytes(),
            (self.packet / "evidence" / "workload.md").read_bytes(),
        )
        self.assertEqual(snapshot(self.packet), before)  # the template is never modified

    def test_round_two_carries_exchange_and_prior_rulings(self):
        packet = make_template(self.root, "followup", prior_rulings=True)
        base = self.runs / "round-2"
        rows = [P1]
        debate_packet.prepare(packet, base, ["a" * 64], rows)
        exchange = (base / "evidence" / "exchange.md").read_text(encoding="utf-8")
        self.assertEqual(exchange, debate_packet.exchange_text(rows))  # snapshot matches expected on read
        self.assertEqual(json.loads(exchange), rows)
        self.assertEqual(list(json.loads(exchange)[0]), ["id", "targets", "claim", "evidence"])
        self.assertEqual(
            (base / "evidence" / "prior-rulings.md").read_bytes(),
            (packet / "evidence" / "prior-rulings.md").read_bytes(),
        )
        staged_packet = (base / "PACKET.md").read_text(encoding="utf-8")
        self.assertIn(debate_packet.marker(2), staged_packet)
        self.assertIn("evidence/exchange.md", staged_packet)
        self.assertIn("evidence/prior-rulings.md", staged_packet)
        validate.preflight(base)  # every appended reference resolves inside the fresh packet

    def test_round_three_appends_the_reply_task_with_cumulative_rows(self):
        packet = make_template(self.root, "r3", prior_rulings=True)
        base = self.runs / "round-3"
        rows = [P1, O1]
        debate_packet.prepare(packet, base, ["a" * 64, "b" * 64], rows)
        staged_packet = (base / "PACKET.md").read_text(encoding="utf-8")
        self.assertIn(debate_packet.marker(3), staged_packet)
        self.assertIn("Answer each open objection by ID", staged_packet)
        self.assertEqual(json.loads((base / "evidence" / "exchange.md").read_text(encoding="utf-8")), rows)

    def test_variant_proof_target_spelling_is_accepted(self):
        packet = make_template(self.root, "variant", proof_target="./evidence/manifest-tail.txt")
        base = self.runs / "variant"
        debate_packet.prepare(packet, base, [], [])
        self.assertEqual(validate.preflight(base).proof_target, "./evidence/manifest-tail.txt")

    def test_token_replacement_preserves_the_rest_of_the_tail(self):
        packet = make_template(self.root, "multiline", tail="prepared by the host\n" + TEMPLATE_TAIL + "\n")
        base = self.runs / "multiline"
        debate_packet.prepare(packet, base, [], [])
        contract = validate.preflight(base)
        self.assertEqual(
            (base / "evidence" / "manifest-tail.txt").read_text(encoding="utf-8"),
            "prepared by the host\n" + contract.token + "\n",
        )
        self.assertNotEqual(contract.token, TEMPLATE_TAIL)

    def test_preserve_crlf_and_reject_ambiguous_template(self):
        tail = self.packet / "evidence/manifest-tail.txt"
        tail.write_bytes(b"notes\r\n" + TEMPLATE_TAIL.encode() + b"\r\n")
        debate_packet.prepare(self.packet, self.base, [], [])
        self.assertEqual((self.base / "evidence/manifest-tail.txt").read_bytes().count(b"\r\n"), 2)

    def test_destination_alias_and_template_alias_rejected(self):
        self.runs.mkdir()
        alias = self.runs / "alias"
        actual = self.runs / "actual"
        actual.mkdir()
        alias.symlink_to(actual)
        with self.assertRaises(validate.PacketError):
            debate_packet.prepare(self.packet, alias / "run", [], [])
        link = self.root / "symlink"
        link.symlink_to(self.packet)
        with self.assertRaises(validate.PacketError):
            debate_packet.prepare(link, self.base, [], [])

    def test_markers_in_code_are_examples_and_unclosed_fences_cannot_hide_round(self):
        task = self.packet / "PACKET.md"
        text = task.read_text()
        task.write_text(text + "\n```text\nXCHECK-DEBATE-ROUND: 2\n```\n")
        self.assertEqual(debate_packet.round_number(self.packet), 0)
        task.write_text(text + "\n```text\n")
        with self.assertRaises(validate.PacketError):
            debate_packet.prepare(self.packet, self.base, [], [])

    def test_prior_rulings_cannot_expose_blind_ids(self):
        packet = make_template(self.root, "rulings", prior_rulings=True)
        (packet / "evidence/prior-rulings.md").write_text("Confirmed according to r-deadbeef")
        with self.assertRaises(validate.PacketError):
            debate_packet.prepare(packet, self.base, ["a" * 64], [P1])
        self.assertFalse(self.base.exists())

    def test_refuses_missing_objections_or_current_round_public_rows(self):
        packet = make_template(self.root, "wrong-round", prior_rulings=True)
        for history, rows in [(["a" * 64], [P1, O1]), (["a" * 64, "b" * 64], [P1]),
                              (["a" * 64], [P1, P1])]:
            with self.subTest(rows=rows), self.assertRaises(validate.PacketError):
                debate_packet.prepare(packet, self.base, history, rows)
            self.assertFalse(self.base.exists())

    def test_bad_round_numbers_are_refused(self):
        for bad in (0, 4, -1, "2", 1.0, True, None):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(validate.PacketError, "must be an integer"):
                    debate_packet.marker(bad)
        self.assertFalse(self.base.exists())

    def test_round_rows_must_match_the_round(self):
        with self.assertRaisesRegex(validate.PacketError, "no prior rounds"):
            debate_packet.prepare(self.packet, self.base, [], [O1])
        self.assertFalse(self.base.exists())
        packet = make_template(self.root, "followup", prior_rulings=True)
        with self.assertRaisesRegex(validate.PacketError, "prior public rows"):
            debate_packet.prepare(packet, self.runs / "round-2", ["a" * 64], [])
        self.assertFalse((self.runs / "round-2").exists())

    def test_private_row_keys_never_reach_a_fresh_packet(self):
        with self.assertRaisesRegex(validate.PacketError, "'source'"):
            debate_packet.prepare(self.packet, self.base, ["a" * 64], [dict(O1, source="r-12345678")])
        self.assertFalse(self.base.exists())
        with self.assertRaisesRegex(validate.PacketError, "claim"):
            debate_packet.prepare(self.packet, self.base, [], [{"id": "P1", "targets": [], "evidence": ""}])
        self.assertFalse(self.base.exists())

    def test_followup_requires_prior_rulings_and_round_one_forbids_them(self):
        bare = make_template(self.root, "bare")
        with self.assertRaisesRegex(validate.PacketError, "prior-rulings"):
            debate_packet.prepare(bare, self.runs / "r2", ["a" * 64], [P1])
        self.assertFalse((self.runs / "r2").exists())
        tainted = make_template(self.root, "tainted", prior_rulings=True)
        with self.assertRaisesRegex(validate.PacketError, "round 1 forbids"):
            debate_packet.prepare(tainted, self.runs / "r1", [], [])
        self.assertFalse((self.runs / "r1").exists())

    def test_template_exchange_md_is_refused(self):
        stale = make_template(self.root, "stale", prior_rulings=True, exchange=True)
        with self.assertRaisesRegex(validate.PacketError, "exchange.md"):
            debate_packet.prepare(stale, self.runs / "r2", ["a" * 64], [P1])
        self.assertFalse((self.runs / "r2").exists())

    def test_staged_packet_cannot_serve_as_a_template(self):
        debate_packet.prepare(self.packet, self.base, [], [])
        with self.assertRaisesRegex(validate.PacketError, "round-agnostic"):
            debate_packet.prepare(self.base, self.runs / "again", [], [])
        self.assertFalse((self.runs / "again").exists())

    def test_wrong_proof_target_is_refused(self):
        packet = make_template(self.root, "other", proof_target="evidence/workload.md")
        with self.assertRaisesRegex(validate.PacketError, "manifest-tail"):
            debate_packet.prepare(packet, self.runs / "other", [], [])
        self.assertFalse((self.runs / "other").exists())

    def test_template_token_must_be_unique_in_the_tail(self):
        packet = make_template(self.root, "double", tail=TEMPLATE_TAIL + "\n" + TEMPLATE_TAIL + "\n")
        with self.assertRaisesRegex(validate.PacketError, "exactly once"):
            debate_packet.prepare(packet, self.runs / "double", [], [])
        self.assertFalse((self.runs / "double").exists())

    def test_existing_destination_is_never_overwritten(self):
        self.base.mkdir(parents=True)
        (self.base / "earlier.md").write_text("existing work\n", encoding="utf-8")
        with self.assertRaisesRegex(validate.PacketError, "refusing to overwrite"):
            debate_packet.prepare(self.packet, self.base, [], [])
        self.assertEqual((self.base / "earlier.md").read_text(encoding="utf-8"), "existing work\n")
        target = self.root / "outside"
        target.mkdir()
        link = self.runs / "link"
        link.symlink_to(target)
        with self.assertRaisesRegex(validate.PacketError, "refusing to overwrite"):
            debate_packet.prepare(self.packet, link, [], [])
        self.assertEqual(list(target.iterdir()), [])  # nothing was written through the symlink

    def test_destination_must_be_a_fresh_path_under_files_root(self):
        outside = self.root / "elsewhere" / "packet"
        with self.assertRaisesRegex(validate.PacketError, "fresh path under"):
            debate_packet.prepare(self.packet, outside, [], [])
        with self.assertRaisesRegex(validate.PacketError, "fresh path under"):
            debate_packet.prepare(self.packet, self.runs, [], [])
        self.assertFalse(outside.exists())
        self.runs.mkdir()
        escape = self.root / "escape"
        escape.mkdir()
        (self.runs / "escape-link").symlink_to(escape)
        with self.assertRaisesRegex(validate.PacketError, "fresh path under"):
            debate_packet.prepare(self.packet, self.runs / "escape-link" / "p", [], [])
        self.assertEqual(list(escape.iterdir()), [])

    def test_destination_must_not_nest_with_the_template(self):
        inner = make_template(self.runs, "inner")
        base = inner / "inside"
        with self.assertRaisesRegex(validate.PacketError, "overlap"):
            debate_packet.prepare(inner, base, [], [])
        self.assertFalse(base.exists())
        self.assertTrue((inner / "PACKET.md").is_file())

    def test_symlinked_template_is_refused(self):
        (self.packet / "evidence" / "link.md").symlink_to(self.packet / "PACKET.md")
        with self.assertRaisesRegex(validate.PacketError, "symlink"):
            debate_packet.prepare(self.packet, self.base, [], [])
        self.assertFalse(self.base.exists())

    def test_partial_failure_cleans_the_fresh_base_and_the_path_stays_usable(self):
        real_copy = shutil.copyfile

        def flaky(src, dst, **kwargs):
            if Path(dst).name == "workload.md":
                raise OSError("simulated write failure")
            return real_copy(src, dst, **kwargs)

        with mock.patch.object(debate_packet.shutil, "copyfile", flaky):
            with self.assertRaises(OSError):
                debate_packet.prepare(self.packet, self.base, [], [])
        self.assertFalse(self.base.exists())
        debate_packet.prepare(self.packet, self.base, [], [])
        self.assertTrue(validate.preflight(self.base).token.startswith(debate_packet.TOKEN_PREFIX))

    def test_marker_and_exchange_text_shapes(self):
        self.assertEqual(debate_packet.marker(2), "XCHECK-DEBATE-ROUND: 2")
        self.assertNotEqual(debate_packet.marker(1), debate_packet.marker(3))
        for bad in (0, 4, "1"):
            with self.assertRaises(validate.PacketError):
                debate_packet.marker(bad)
        text = debate_packet.exchange_text([P1, O1])
        self.assertTrue(text.endswith("\n"))
        rows = json.loads(text)
        self.assertEqual([r["id"] for r in rows], ["P1", "O1"])
        self.assertEqual(list(rows[0]), ["id", "targets", "claim", "evidence"])
        self.assertEqual(debate_packet.exchange_text([]), "[]\n")
        self.assertIn("arrêt", debate_packet.exchange_text([dict(P1, claim="arrêt à 32 requêtes")]))


if __name__ == "__main__":
    unittest.main()
