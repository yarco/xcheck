"""Tests for xcheck.debate_claims: parse_round, public_rows, coverage."""

import json
import unittest

import test_xcheck  # establish the source checkout on sys.path
from xcheck import debate_claims as dc

SOURCES = {"r-aaaa0001": "lane-alpha", "r-bbbb0002": "lane-beta", "r-cccc0003": "lane-gamma"}


def adj(rows) -> str:
    return "# ADJUDICATION.blind.md\n\n```xcheck-debate\n" + json.dumps(rows) + "\n```\n"


def row(rid, targets, claim, evidence, source):
    return {"id": rid, "targets": targets, "claim": claim, "evidence": evidence, "source": source}


class ParseRoundTest(unittest.TestCase):
    def test_round1_proposals_replace_blind_source_with_lane(self):
        text = adj([
            row("P1", [], "batch by 32", "fixed cost per call", "r-aaaa0001"),
            row("P2", [], "dispatch now", "no queue wait", "r-bbbb0002"),
        ])
        rows = dc.parse_round(text, 1, SOURCES, [])
        self.assertEqual([r["id"] for r in rows], ["P1", "P2"])
        self.assertEqual([r["source"] for r in rows], ["lane-alpha", "lane-beta"])
        for r in rows:
            self.assertEqual(set(r), {"id", "targets", "claim", "evidence", "source"})

    def test_round2_objection_targets_proposal(self):
        prior = dc.parse_round(adj([row("P1", [], "batch", "cost", "r-aaaa0001")]), 1, SOURCES, [])
        text = adj([row("O1", ["P1"], "first request waits 310 ms", "310 ms calculated", "r-bbbb0002")])
        rows = dc.parse_round(text, 2, SOURCES, prior)
        self.assertEqual(rows[0]["targets"], ["P1"])
        self.assertEqual(rows[0]["source"], "lane-beta")

    def test_round3_reply_targets_objection_plus_optional_proposal(self):
        prior = [
            {"id": "P1", "targets": [], "claim": "batch", "evidence": "cost", "source": "lane-alpha"},
            {"id": "O1", "targets": ["P1"], "claim": "waits", "evidence": "310 ms", "source": "lane-beta"},
        ]
        text = adj([row("R1", ["O1", "P1"], "flush at 32 or 10 ms", "timer never reset", "r-aaaa0001")])
        rows = dc.parse_round(text, 3, SOURCES, prior)
        self.assertEqual(rows[0]["targets"], ["O1", "P1"])

    def test_empty_array_stops(self):
        self.assertEqual(dc.parse_round(adj([]), 1, SOURCES, []), [])

    def test_missing_fence_raises(self):
        with self.assertRaisesRegex(ValueError, "exactly one xcheck-debate fence, found 0"):
            dc.parse_round("no fence here", 1, SOURCES, [])

    def test_duplicate_fences_raise(self):
        text = adj([row("P1", [], "a", "b", "r-aaaa0001")]) + adj([row("P2", [], "c", "d", "r-bbbb0002")])
        with self.assertRaisesRegex(ValueError, "found 2"):
            dc.parse_round(text, 1, SOURCES, [])

    def test_unterminated_fence_raises(self):
        text = "```xcheck-debate\n" + json.dumps([row("P1", [], "a", "b", "r-aaaa0001")])
        with self.assertRaisesRegex(ValueError, "unterminated"):
            dc.parse_round(text, 1, SOURCES, [])

    def test_malformed_fence_info_raises(self):
        text = "```xcheck-debate extra\n[]\n```\n"
        with self.assertRaisesRegex(ValueError, "malformed fence info"):
            dc.parse_round(text, 1, SOURCES, [])

    def test_other_fences_are_ignored(self):
        text = "```json\n[]\n```\n" + adj([row("P1", [], "a", "b", "r-aaaa0001")])
        rows = dc.parse_round(text, 1, SOURCES, [])
        self.assertEqual(len(rows), 1)

    def test_non_array_raises(self):
        with self.assertRaisesRegex(ValueError, "JSON array"):
            dc.parse_round("```xcheck-debate\n{}\n```\n", 1, SOURCES, [])

    def test_invalid_json_raises(self):
        with self.assertRaisesRegex(ValueError, "invalid JSON"):
            dc.parse_round("```xcheck-debate\nnot json\n```\n", 1, SOURCES, [])

    def test_duplicate_json_key_raises(self):
        raw = '{"id":"P1","id":"P2","targets":[],"claim":"a","evidence":"b","source":"r-aaaa0001"}'
        with self.assertRaisesRegex(ValueError, "duplicate JSON key 'id'"):
            dc.parse_round(f"```xcheck-debate\n[{raw}]\n```\n", 1, SOURCES, [])

    def test_unknown_and_missing_fields_raise(self):
        base = row("P1", [], "a", "b", "r-aaaa0001")
        with self.assertRaisesRegex(ValueError, "unknown \\['extra'\\]"):
            dc.parse_round(adj([{**base, "extra": 1}]), 1, SOURCES, [])
        with self.assertRaisesRegex(ValueError, "missing \\['source'\\]"):
            dc.parse_round(adj([{k: v for k, v in base.items() if k != "source"}]), 1, SOURCES, [])

    def test_bad_ids_raise(self):
        for bad in ("P0", "P01", "p1", "P1x", "1P", "O1", 5, None):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "bad id"):
                    dc.parse_round(adj([row(bad, [], "a", "b", "r-aaaa0001")]), 1, SOURCES, [])

    def test_duplicate_id_in_round_and_against_prior_raise(self):
        text = adj([
            row("P1", [], "a", "b", "r-aaaa0001"),
            row("P1", [], "c", "d", "r-bbbb0002"),
        ])
        with self.assertRaisesRegex(ValueError, "duplicate id 'P1'"):
            dc.parse_round(text, 1, SOURCES, [])
        prior = [{"id": "P1", "targets": [], "claim": "a", "evidence": "b", "source": "lane-alpha"}]
        with self.assertRaisesRegex(ValueError, "duplicate id 'P1'"):
            dc.parse_round(adj([row("P1", [], "c", "d", "r-bbbb0002")]), 1, SOURCES, prior)

    def test_stale_target_raises(self):
        prior = [{"id": "P1", "targets": [], "claim": "a", "evidence": "b", "source": "lane-alpha"}]
        text = adj([row("O1", ["P9"], "x", "y", "r-bbbb0002")])
        with self.assertRaisesRegex(ValueError, "stale target 'P9'"):
            dc.parse_round(text, 2, SOURCES, prior)

    def test_round1_nonempty_targets_raise(self):
        prior = [{"id": "P1", "targets": [], "claim": "a", "evidence": "b", "source": "lane-alpha"}]
        text = adj([row("P2", ["P1"], "x", "y", "r-bbbb0002")])
        with self.assertRaisesRegex(ValueError, "break the round 1 rules"):
            dc.parse_round(text, 1, SOURCES, prior)

    def test_round2_must_target_proposals(self):
        prior = [{"id": "P1", "targets": [], "claim": "a", "evidence": "b", "source": "lane-alpha"}]
        with self.assertRaisesRegex(ValueError, "break the round 2 rules"):
            dc.parse_round(adj([row("O1", [], "x", "y", "r-bbbb0002")]), 2, SOURCES, prior)
        rows = dc.parse_round(adj([row("O1", ["P1"], "x", "y", "r-bbbb0002")]), 2, SOURCES, prior)
        self.assertEqual(len(rows), 1)

    def test_round3_requires_objection_target(self):
        prior = [
            {"id": "P1", "targets": [], "claim": "a", "evidence": "b", "source": "lane-alpha"},
            {"id": "O1", "targets": ["P1"], "claim": "x", "evidence": "y", "source": "lane-beta"},
        ]
        with self.assertRaisesRegex(ValueError, "break the round 3 rules"):
            dc.parse_round(adj([row("R1", ["P1"], "x", "y", "r-aaaa0001")]), 3, SOURCES, prior)
        with self.assertRaisesRegex(ValueError, "stale target 'R1'"):
            dc.parse_round(adj([row("R1", ["R1"], "x", "y", "r-aaaa0001")]), 3, SOURCES, prior)

    def test_wrong_types_raise(self):
        base = row("P1", [], "a", "b", "r-aaaa0001")
        cases = [
            {**base, "targets": "P1"},
            {**base, "targets": [1]},
            {**base, "targets": ["P1", "P1"]},
            {**base, "claim": 5},
            {**base, "evidence": None},
            {**base, "source": 7},
            {**base, "id": ["P1"]},
        ]
        for bad in cases:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    dc.parse_round(adj([bad]), 1, SOURCES, [])

    def test_blank_claim_or_evidence_raise(self):
        for field in ("claim", "evidence"):
            with self.subTest(field=field):
                bad = row("P1", [], "a", "b", "r-aaaa0001")
                bad[field] = "   "
                with self.assertRaisesRegex(ValueError, field):
                    dc.parse_round(adj([bad]), 1, SOURCES, [])

    def test_unknown_source_raises(self):
        with self.assertRaisesRegex(ValueError, "present in sources"):
            dc.parse_round(adj([row("P1", [], "a", "b", "r-dddd0004")]), 1, SOURCES, [])

    def test_leaked_blind_id_in_prose_raises(self):
        with self.assertRaisesRegex(ValueError, "leaked blind id 'r-aaaa0001' in claim"):
            dc.parse_round(adj([row("P1", [], "see r-aaaa0001 notes", "b", "r-bbbb0002")]), 1, SOURCES, [])
        with self.assertRaisesRegex(ValueError, "in evidence"):
            dc.parse_round(adj([row("P1", [], "a", "from r-bbbb0002", "r-aaaa0001")]), 1, SOURCES, [])

    def test_bad_round_number_raises(self):
        for bad in (0, 4, -1, "1", 1.0, True, None):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "round number"):
                    dc.parse_round(adj([]), bad, SOURCES, [])

    def test_bad_sources_raise(self):
        for bad in ({"r-aaaa0001": ""}, {"": "lane"}, {"r-aaaa0001": 3}, ["x"]):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "sources"):
                    dc.parse_round(adj([]), 1, bad, [])


    def test_rejects_example_fence_nested_in_other_code(self):
        example = "````markdown\n" + adj([]) + "````\n"
        with self.assertRaises(ValueError):
            dc.parse_round(example, 1, SOURCES, [])
        self.assertEqual(dc.parse_round(example + adj([]), 1, SOURCES, []), [])

    def test_unsafe_values_fail_before_reveal(self):
        for key, value in [("id","P1\n"), ("evidence","r-deadbeef"),
                           ("claim","_r-aaaa0001_"), ("claim","\ud800"),
                           ("claim","MANIFEST_TAIL_TOKEN: deadbeef")]:
            with self.subTest(key=key, value=value):
                bad = row("P1", [], "a", "b", "r-aaaa0001")
                bad[key] = value
                with self.assertRaises(ValueError):
                    dc.parse_round(adj([bad]), 1, SOURCES, [])


class PublicRowsTest(unittest.TestCase):
    def test_projects_safe_fields_and_drops_source(self):
        rows = [
            {"id": "P1", "targets": [], "claim": "batch", "evidence": "cost", "source": "lane-alpha"},
            {"id": "O1", "targets": ["P1"], "claim": "waits", "evidence": "310 ms", "source": "lane-beta"},
        ]
        pub = dc.public_rows(rows)
        self.assertEqual(pub, [
            {"id": "P1", "targets": [], "claim": "batch", "evidence": "cost"},
            {"id": "O1", "targets": ["P1"], "claim": "waits", "evidence": "310 ms"},
        ])

    def test_rejects_blind_id_pattern_in_prose(self):
        rows = [{"id": "P1", "targets": [], "claim": "see r-aaaa0001", "evidence": "b"}]
        with self.assertRaisesRegex(ValueError, "leaked blind id .* in claim"):
            dc.public_rows(rows, private=False)

    def test_rejects_malformed_rows(self):
        cases = [
            [{"targets": [], "claim": "a", "evidence": "b"}],
            [{"id": "P1", "claim": "a", "evidence": "b"}],
            [{"id": "P0", "targets": [], "claim": "a", "evidence": "b"}],
            [{"id": "P1", "targets": [], "claim": " ", "evidence": "b"}],
            [{"id": "P1", "targets": ["X9"], "claim": "a", "evidence": "b"}],
            [{"id": "P1", "targets": [], "claim": "a", "evidence": "b"},
             {"id": "P1", "targets": [], "claim": "c", "evidence": "d"}],
            ["not a dict"],
            "not a list",
        ]
        for bad in cases:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    dc.public_rows(bad, private=False)


class CoverageTest(unittest.TestCase):
    def _row(self, rid, targets, lane):
        return {"id": rid, "targets": targets, "claim": "c", "evidence": "e", "source": lane}

    def test_documented_example_is_complete(self):
        rows = [
            self._row("P1", [], "lane-alpha"),
            self._row("P2", [], "lane-beta"),
            self._row("O1", ["P1"], "lane-beta"),
            self._row("R1", ["O1", "P1"], "lane-alpha"),
        ]
        self.assertEqual(dc.coverage(rows), {"complete": True, "unanswered": []})

    def test_unanswered_objections_reported(self):
        rows = [
            self._row("P1", [], "lane-alpha"),
            self._row("P2", [], "lane-beta"),
            self._row("O1", ["P1"], "lane-beta"),
            self._row("O10", ["P2"], "lane-alpha"),
            self._row("O2", ["P2"], "lane-alpha"),
            self._row("R1", ["O1"], "lane-alpha"),
        ]
        self.assertEqual(dc.coverage(rows), {"complete": True, "unanswered": ["O2", "O10"]})

    def test_single_opening_lane_is_not_complete(self):
        rows = [
            self._row("P1", [], "lane-alpha"),
            self._row("P2", [], "lane-alpha"),
            self._row("O1", ["P1"], "lane-beta"),
            self._row("R1", ["O1"], "lane-beta"),
        ]
        self.assertEqual(dc.coverage(rows), {"complete": False, "unanswered": []})

    def test_chain_must_span_two_lanes(self):
        rows = [
            self._row("P1", [], "lane-alpha"),
            self._row("P2", [], "lane-beta"),
            self._row("O1", ["P1"], "lane-alpha"),
            self._row("R1", ["O1"], "lane-alpha"),
        ]
        self.assertEqual(dc.coverage(rows), {"complete": False, "unanswered": []})

    def test_no_reply_chain_is_not_complete(self):
        rows = [
            self._row("P1", [], "lane-alpha"),
            self._row("P2", [], "lane-beta"),
            self._row("O1", ["P1"], "lane-beta"),
        ]
        self.assertEqual(dc.coverage(rows), {"complete": False, "unanswered": ["O1"]})

    def test_empty_rows(self):
        self.assertEqual(dc.coverage([]), {"complete": False, "unanswered": []})

    def test_bad_rows_raise(self):
        for bad in ([{"targets": [], "source": "x"}], [{"id": "P1", "source": "x"}], "nope"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    dc.coverage(bad)


class EndToEndParseTest(unittest.TestCase):
    def test_three_rounds_accumulate_to_public_rows_and_coverage(self):
        r1 = dc.parse_round(adj([
            row("P1", [], "batch by 32", "fixed cost per call", "r-aaaa0001"),
            row("P2", [], "dispatch now", "no queue wait", "r-bbbb0002"),
        ]), 1, SOURCES, [])
        r2 = dc.parse_round(adj([
            row("O1", ["P1"], "first request waits 310 ms", "310 ms calculated", "r-bbbb0002"),
        ]), 2, SOURCES, r1)
        r3 = dc.parse_round(adj([
            row("R1", ["O1", "P1"], "flush at 32 or 10 ms", "timer never reset", "r-aaaa0001"),
        ]), 3, SOURCES, r1 + r2)
        accumulated = r1 + r2 + r3
        pub = dc.public_rows(accumulated)
        self.assertEqual([p["id"] for p in pub], ["P1", "P2", "O1", "R1"])
        self.assertTrue(all(set(p) == {"id", "targets", "claim", "evidence"} for p in pub))
        self.assertEqual(dc.coverage(accumulated), {"complete": True, "unanswered": []})


if __name__ == "__main__":
    unittest.main()
