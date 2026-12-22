"""Attended debate through the installed CLI with disposable homes and fake native streams."""
import json
import unittest

import test_runtime_e2e as runtime
import test_xcheck as support


def claim(name, source, *targets):
    return dict(id=name, source=source, targets=list(targets),
                claim=f"Argument {name}", evidence=f"Observation {name}")


class DebateWorkflow(unittest.TestCase):
    setUp = support.EndToEnd.setUp
    xcheck = runtime.RuntimeHandoff.xcheck
    make_writable = staticmethod(runtime.RuntimeHandoff.make_writable)
    lanes = "codex:gpt-6.2-sol:high,claude:claude-opus-5-5:high"

    def call(self, *args, code=0):
        p = self.xcheck(*args)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        return p.stdout if not code else p.stderr

    def prepare(self, *history, code=0):
        dest = self.root / f"round {len(history) + 1}"
        self.call("debate", "prepare", "--packet", self.base, "--base", dest,
                  *(["--after", *history] if history else []), code=code)
        if code:
            self.assertFalse(dest.exists())
        return dest

    def launch(self, base, *options, code=0):
        self.call("run", "--base", base, "--orch", "other", "--mode", "headless",
                  "--skip-capacity", "--web", "packet", "--lanes", self.lanes, *options, code=code)
        if code:
            self.assertFalse((base / ".launched").exists())
            return
        reviews = json.loads((base / "blind/MANIFEST.json").read_text())["reviews"]
        self.assertEqual([r["status"] for r in reviews], ["done", "done"])
        return [r["blind_id"] for r in reviews]

    def adjudicate(self, base, ids, rows, code=0):
        adj = base / "ADJUDICATION.blind.md"
        adj.write_text("private reasoning\n" + "\n".join(ids) + "\n```xcheck-debate\n"
                       + json.dumps(rows) + "\n```\n")
        self.call("status", "--base", base, "--reveal", "--adjudication", adj, code=code)
        if not code:
            (base / "CONSENSUS.md").write_text("Private decision and names\n")
        else:
            self.assertFalse((base / "reveal.json").exists())
        return adj

    def test_three_rounds_preserve_privacy_and_lineage(self):
        first = self.prepare()
        self.launch(first, "--no-blind", code=2)
        self.lanes = self.lanes.split(",")[0]
        self.launch(first, code=2)
        del self.lanes
        ids = self.launch(first)
        self.call("debate", "report", first, code=2)
        self.assertFalse((first / "reveal.json").exists())
        self.call("status", "--base", first, "--reveal", code=2)
        self.adjudicate(first, ids, [claim("P1", "r-deadbeef")], code=2)
        adj = self.adjudicate(first, ids, [claim("P1", ids[0]), claim("P2", ids[1])])
        original = adj.read_bytes()
        adj.write_bytes(original + b"changed")
        self.prepare(first, code=2)
        adj.write_bytes(original)
        (self.base / "evidence/prior-rulings.md").write_text("Prior tests inconclusive.")
        self.call("debate", "prepare", "--packet", self.base, "--base", first / ".packet/evidence/sub",
                  "--after", first, code=2)
        second = self.prepare(first)
        exchange = (second / "evidence/exchange.md").read_text()
        for phrase in [*ids, "source", "private reasoning", "Private decision", "claude", "codex", str(first)]:
            self.assertNotIn(phrase, exchange)
        self.assertIn("Argument P2", exchange)
        ids = self.launch(second)
        self.adjudicate(second, ids, [claim("O1", ids[0], "P9")], code=2)
        self.adjudicate(second, ids, [claim("O1", ids[0], "P1", "P2"), claim("O2", ids[1], "P2")])
        self.call("debate", "report", second, first, code=2)
        self.assertFalse(json.loads(self.call("debate", "report", first, second))["complete"])
        third = self.prepare(first, second)
        ids = self.launch(third)
        self.adjudicate(third, ids, [claim("R1", ids[0], "O1")])
        report = json.loads(self.call("debate", "report", first, second, third))
        self.assertTrue(report["complete"])
        self.assertEqual(report["unanswered"], ["O2"])
        self.prepare(first, second, third, code=2)
        self.assertEqual(len({(b / ".packet/evidence/manifest-tail.txt").read_text()
                              for b in (first, second, third)}), 3)

    def test_insufficient_opening_coverage_stops(self):
        first = self.prepare()
        ids = self.launch(first)
        self.adjudicate(first, ids, [claim("P1", ids[0]), claim("P2", ids[0])])
        (self.base / "evidence/prior-rulings.md").write_text("Unresolved")
        self.prepare(first, code=2)
        self.assertFalse(json.loads(self.call("debate", "report", first))["complete"])

    def test_invalid_answers_cannot_supply_a_proposal(self):
        first = self.prepare()
        p = self.xcheck("run", "--base", first, "--orch", "other", "--mode", "headless",
                        "--skip-capacity", "--web", "packet", "--lanes", self.lanes, mode="invalid")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        reviews = json.loads((first / "blind/MANIFEST.json").read_text())["reviews"]
        ids = [r["blind_id"] for r in reviews]
        self.adjudicate(first, ids, [claim("P1", ids[0])], code=2)
        self.adjudicate(first, ids, [])
        self.assertFalse(json.loads(self.call("debate", "report", first))["complete"])

    def test_no_objections_and_mismatched_history(self):
        first = self.prepare()
        ids = self.launch(first)
        self.adjudicate(first, ids, [claim("P1", ids[0]), claim("P2", ids[1])])
        alternate = self.root / "different opening"
        self.call("debate", "prepare", "--base", alternate, "--packet", self.base)
        ids = self.launch(alternate)
        self.adjudicate(alternate, ids, [claim("P1", ids[0]), claim("P2", ids[1])])
        (self.base / "evidence/prior-rulings.md").write_text("Unresolved")
        second = self.prepare(first)
        ids = self.launch(second)
        self.adjudicate(second, ids, [])
        self.call("debate", "report", alternate, second, code=2)
        self.assertFalse(json.loads(self.call("debate", "report", first, second))["complete"])
        self.prepare(first, second, code=2)

    def test_zero_answers_report_incomplete_and_cannot_advance(self):
        first = self.prepare()
        p = self.xcheck("run", "--base", first, "--orch", "other", "--mode", "headless",
                        "--skip-capacity", "--lanes", self.lanes, mode="error")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse((first / "blind").exists())
        self.adjudicate(first, [], [])
        report = json.loads(self.call("debate", "report", first))
        self.assertFalse(report["complete"])
        self.assertEqual(report["arguments"], [])
        self.prepare(first, code=2)
        next((first / "lanes").glob("*/exit.json")).unlink()
        self.call("debate", "report", first, code=2)

    def test_refuses_incomplete_merge_and_modified_public_exchange(self):
        first = self.prepare()
        ids = self.launch(first)
        self.adjudicate(first, ids, [claim("P1", ids[0]), claim("P2", ids[1])])
        (self.base / "evidence/prior-rulings.md").write_text("Unresolved")
        reveal = first / "reveal.json"
        original = reveal.read_bytes()
        forged = json.loads(original)
        forged["mapping"][0]["lane"], forged["mapping"][1]["lane"] = (
            forged["mapping"][1]["lane"], forged["mapping"][0]["lane"])
        reveal.write_text(json.dumps(forged))
        self.prepare(first, code=2)
        reveal.write_bytes(original)
        (first / "CONSENSUS.md").unlink()
        self.prepare(first, code=2)
        (first / "CONSENSUS.md").write_text("Continue")
        second = self.prepare(first)
        (second / "evidence/exchange.md").write_text("[]")
        self.launch(second, code=2)
