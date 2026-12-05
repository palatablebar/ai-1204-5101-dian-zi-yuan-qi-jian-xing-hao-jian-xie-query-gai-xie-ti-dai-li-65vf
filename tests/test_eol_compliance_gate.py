"""Unit tests for M4 eol_compliance_gate covering TRAP-25 UTC windows and TRAP-54 cache flush."""

from __future__ import annotations

import unittest

from elec_bom_query.bom_synonym_graph import RewriteCandidate
from elec_bom_query.eol_compliance_gate import (
    ComplianceStatus,
    EolComplianceGateService,
    InterceptDecision,
)
from elec_bom_query.lexicon_release_ctrl import EditionPayload, EditionSnapshot, EolRuleSpec


def _make_edition_with_rules(edition_id: str, config_hash: str, rules: list[EolRuleSpec]) -> EditionSnapshot:
    return EditionSnapshot(
        edition_version=1,
        edition_id=edition_id,
        description="compliance test",
        config_hash=config_hash,
        payload=EditionPayload(eol_rules=tuple(rules)),
        created_at_utc="2026-06-01T00:00:00Z",
    )


def _cand(part: str, weight: float = 0.95) -> RewriteCandidate:
    return RewriteCandidate(part_code=part, cumulative_weight=weight, best_depth=1, relation="ALT")


class TestEolComplianceGate(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = EolComplianceGateService()

    def test_trap25_utc_timezone_offset_and_half_open_boundary(self) -> None:
        """TRAP-25: 2026-06-01T00:00:00+08:00 equals 2026-05-31T16:00:00Z; half-open [start, end) enforced."""
        ed = _make_edition_with_rules(
            "ed-tz",
            "hash-tz",
            [
                EolRuleSpec(
                    rule_id="EOL-TZ-1",
                    pattern="GRM21BR71H104KA01L",
                    match_type="EXACT",
                    status="EOL",
                    reason="PCN migration window",
                    effective_from="2026-06-01T00:00:00+08:00",
                    effective_until="2026-07-01T00:00:00Z",
                    rohs_compliant=True,
                    recommended_replacement="CL21B104KBCNNNC",
                )
            ],
        )
        cands = (_cand("GRM21BR71H104KA01L"),)

        # 1 second before cutover in UTC -> ALLOWED
        before = self.gate.evaluate_candidates(cands, ed, eval_time_utc="2026-05-31T15:59:59Z")
        self.assertEqual(len(before.blocked_tickets), 0)
        self.assertEqual(len(before.passed_candidates), 1)

        # Exact cutover instant in UTC (2026-05-31T16:00:00Z == 2026-06-01T00:00:00+08:00) -> BLOCKED
        at_start = self.gate.evaluate_candidates(cands, ed, eval_time_utc="2026-05-31T16:00:00Z")
        self.assertEqual(len(at_start.blocked_tickets), 1)
        self.assertEqual(at_start.blocked_tickets[0].recommended_replacement, "CL21B104KBCNNNC")

        # Exact effective_until instant -> half-open excludes end -> ALLOWED
        at_end = self.gate.evaluate_candidates(cands, ed, eval_time_utc="2026-07-01T00:00:00Z")
        self.assertEqual(len(at_end.blocked_tickets), 0)
        self.assertEqual(len(at_end.passed_candidates), 1)

    def test_trap25_overlapping_rule_severity_precedence(self) -> None:
        """TRAP-25: PROHIBITED overrides NRND when overlapping windows both match."""
        ed = _make_edition_with_rules(
            "ed-prec",
            "hash-prec",
            [
                EolRuleSpec("R-NRND", "LM358*", "PREFIX", "NRND", "legacy", "2025-01-01T00:00:00Z", None),
                EolRuleSpec("R-PROHIB", "LM358N", "EXACT", "PROHIBITED", "banned", "2026-01-01T00:00:00Z", None),
            ],
        )
        res = self.gate.evaluate_candidates((_cand("LM358N"), _cand("LM358DR")), ed, "2026-06-01T00:00:00Z")
        self.assertEqual(len(res.blocked_tickets), 1)
        self.assertEqual(res.blocked_tickets[0].status, ComplianceStatus.PROHIBITED)
        self.assertEqual(res.blocked_tickets[0].rule_id, "R-PROHIB")
        self.assertEqual(len(res.warned_tickets), 1)
        self.assertEqual(res.passed_candidates[0].decision, InterceptDecision.WARN)

    def test_rohs_prefix_rule_blocks_non_compliant_parts(self) -> None:
        ed = _make_edition_with_rules(
            "ed-rohs",
            "hash-rohs",
            [
                EolRuleSpec(
                    "ROHS-1", "SN74LS*", "PREFIX", "ROHS_RESTRICTED",
                    "SnPb leaded finish", "2025-01-01T00:00:00Z", None,
                    rohs_compliant=False, recommended_replacement="SN74HCT00DR",
                )
            ],
        )
        res = self.gate.evaluate_candidates((_cand("SN74LS00N"),), ed, "2026-06-01T00:00:00Z")
        self.assertEqual(len(res.blocked_tickets), 1)
        self.assertFalse(res.blocked_tickets[0].rohs_compliant)

    def test_malformed_eval_timestamp_degrades_gracefully(self) -> None:
        ed = _make_edition_with_rules("ed-badts", "hash-badts", [])
        res = self.gate.evaluate_candidates((_cand("CL21B104KBCNNNC"),), ed, eval_time_utc="not-a-timestamp")
        self.assertIn("invalid_eval_time_fallback_utc", res.warnings)
        self.assertEqual(len(res.passed_candidates), 1)

    def test_trap54_compliance_cache_flushed_on_edition_hash_update(self) -> None:
        """TRAP-54: Adding a new EOL rule under new config_hash invalidates cached ALLOW verdict."""
        ed1 = _make_edition_with_rules("ed-1", "hash-1", [])
        ed2 = _make_edition_with_rules(
            "ed-2",
            "hash-2",
            [EolRuleSpec("EOL-NEW", "AO3400A", "EXACT", "EOL", "discontinued", "2026-01-01T00:00:00Z", None)],
        )
        cands = (_cand("AO3400A"),)
        r1 = self.gate.evaluate_candidates(cands, ed1, "2026-06-01T00:00:00Z")
        r1_hit = self.gate.evaluate_candidates(cands, ed1, "2026-06-01T00:00:00Z")
        self.assertFalse(r1.cache_hit)
        self.assertTrue(r1_hit.cache_hit)
        self.assertEqual(len(r1_hit.blocked_tickets), 0)

        r2 = self.gate.evaluate_candidates(cands, ed2, "2026-06-01T00:00:00Z")
        self.assertFalse(r2.cache_hit)
        self.assertEqual(len(r2.blocked_tickets), 1)
        self.assertEqual(self.gate.cache_telemetry().invalidations, 1)

    def test_nrnd_part_passes_with_warning_ticket(self) -> None:
        ed = _make_edition_with_rules(
            "ed-nrnd",
            "hash-nrnd",
            [EolRuleSpec("N1", "AMS1117-3.3", "EXACT", "NRND", "legacy LDO", "2026-01-01T00:00:00Z", None)],
        )
        res = self.gate.evaluate_candidates((_cand("AMS1117-3.3"),), ed, "2026-06-01T00:00:00Z")
        self.assertEqual(len(res.passed_candidates), 1)
        self.assertEqual(len(res.warned_tickets), 1)
        self.assertEqual(len(res.blocked_tickets), 0)

    def test_invalid_inverted_window_rule_ignored_safely(self) -> None:
        ed = _make_edition_with_rules(
            "ed-inv",
            "hash-inv",
            [
                EolRuleSpec(
                    "BAD-WIN", "CL21B104KBCNNNC", "EXACT", "EOL",
                    "corrupted window", "2026-09-01T00:00:00Z", "2026-01-01T00:00:00Z",
                )
            ],
        )
        res = self.gate.evaluate_candidates((_cand("CL21B104KBCNNNC"),), ed, "2026-06-01T00:00:00Z")
        self.assertEqual(len(res.blocked_tickets), 0)
        self.assertEqual(len(res.passed_candidates), 1)


if __name__ == "__main__":
    unittest.main()
