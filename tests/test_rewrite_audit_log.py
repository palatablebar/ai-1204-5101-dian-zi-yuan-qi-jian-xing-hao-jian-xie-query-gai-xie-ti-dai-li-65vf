"""Unit tests for M7 rewrite_audit_log covering WAL persistence, atomic export, and replay checks."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from elec_bom_query.bom_synonym_graph import CycleReport, RewriteCandidate, RewriteTreeResult
from elec_bom_query.core import WalRegistry
from elec_bom_query.eol_compliance_gate import (
    ComplianceEvaluationResult,
    ComplianceInterceptTicket,
    ComplianceStatus,
    InterceptDecision,
)
from elec_bom_query.lexicon_release_ctrl import EditionPayload, EditionSnapshot
from elec_bom_query.rewrite_audit_log import AuditQueryFilter, RewriteAuditService
from elec_bom_query.temp_grade_ranker import (
    OodAssessment,
    RankedCandidate,
    RankingDecision,
    RankingResult,
)


class TestRewriteAuditLog(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "audit.db"
        self.registry = WalRegistry(self.db_path)
        self.audit = RewriteAuditService(self.registry)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _sample_stage_outputs(self, edition_id: str, config_hash: str, blocked_part: str | None = None, top: str = "CL21B104KBCNNNC"):
        edition = EditionSnapshot(1, edition_id, "desc", config_hash, EditionPayload(), "2026-06-01T00:00:00Z")
        tree = RewriteTreeResult(
            edition_id=edition_id,
            config_hash=config_hash,
            seeds=("CAP:0805:100nF:50V:X7R",),
            tree_nodes=(),
            candidates=(RewriteCandidate(top, 0.94, 1, "SPEC_TO_MPN"),),
            cycle_breaks=0,
            pruned_by_beam=0,
            pruned_by_electrical_guard=0,
            cache_hit=False,
            cycle_report=CycleReport(),
        )
        tickets = ()
        if blocked_part:
            tickets = (
                ComplianceInterceptTicket(
                    ticket_id="INT-ABC123",
                    part_code=blocked_part,
                    rule_id="EOL-1",
                    status=ComplianceStatus.EOL,
                    decision=InterceptDecision.BLOCK,
                    reason="discontinued",
                    effective_from_utc="2026-01-01T00:00:00Z",
                    effective_until_utc=None,
                    evaluated_at_utc="2026-06-01T00:00:00Z",
                    edition_id=edition_id,
                    rohs_compliant=True,
                    recommended_replacement=top,
                ),
            )
        comp = ComplianceEvaluationResult(
            edition_id=edition_id,
            config_hash=config_hash,
            evaluated_at_utc="2026-06-01T00:00:00Z",
            passed_candidates=(),
            blocked_tickets=tickets,
        )
        ranking = RankingResult(
            decision=RankingDecision.ACCEPT,
            temperature_used=1.35,
            top_candidate=top,
            top_probability=0.82,
            top_margin=0.45,
            candidates=(RankedCandidate(1, top, 2.6, 0.82, "AUTOMOTIVE_G1", True, "ACTIVE", "0805"),),
            ood_assessment=OodAssessment(False, -2.9, 2.6, 0.2, 1.0, ()),
        )
        return edition, tree, comp, ranking

    def test_record_persisted_and_queryable_by_edition_and_request(self) -> None:
        ed, tree, comp, rank = self._sample_stage_outputs("ed-v1", "hash-1", blocked_part="GRM21BR71H104KA01L")
        saved = self.audit.record_execution("req-001", "0805 100nF 50V X7R", ed, tree, comp, rank)
        self.assertEqual(saved.blocked_count, 1)

        by_ed = self.audit.query(AuditQueryFilter(edition_id="ed-v1"))
        self.assertEqual(len(by_ed), 1)
        self.assertEqual(by_ed[0].audit_id, saved.audit_id)
        self.assertEqual(by_ed[0].blocked_parts[0]["part_code"], "GRM21BR71H104KA01L")

    def test_atomic_json_export_produces_verifiable_manifest_without_temp_residue(self) -> None:
        ed, tree, comp, rank = self._sample_stage_outputs("ed-v1", "hash-1")
        self.audit.record_execution("req-exp-1", "0805 100nF 50V X7R", ed, tree, comp, rank)
        out_path = Path(self.tmpdir.name) / "exports" / "audit_export.json"
        manifest = self.audit.export_json(out_path)

        self.assertTrue(out_path.is_file())
        self.assertEqual(manifest.record_count, 1)
        self.assertEqual(len(manifest.payload_sha256), 64)
        loaded = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(loaded["payload_sha256"], manifest.payload_sha256)
        # Ensure atomic replace left no stray .tmp files behind
        tmp_leftovers = list(out_path.parent.glob("*.tmp"))
        self.assertEqual(tmp_leftovers, [])

    def test_same_edition_replay_verifies_exact_determinism(self) -> None:
        ed, tree, comp, rank = self._sample_stage_outputs("ed-v1", "hash-1")
        rec1 = self.audit.record_execution("req-det", "0805 100nF 50V X7R", ed, tree, comp, rank)
        rec2 = self.audit.record_execution("req-det", "0805 100nF 50V X7R", ed, tree, comp, rank)
        summary = self.audit.compare_record_sets([rec1], [rec2])
        self.assertTrue(summary.same_edition_replay)
        self.assertTrue(summary.deterministic_verified)
        self.assertEqual(summary.exact_match_count, 1)

    def test_cross_edition_replay_detects_newly_blocked_parts_and_top1_shift(self) -> None:
        ed1, t1, c1, r1 = self._sample_stage_outputs("ed-v1", "h1", blocked_part=None, top="GRM21BR71H104KA01L")
        ed2, t2, c2, r2 = self._sample_stage_outputs("ed-v2", "h2", blocked_part="GRM21BR71H104KA01L", top="CL21B104KBCNNNC")
        rec1 = self.audit.record_execution("req-x", "0805 100nF 50V X7R", ed1, t1, c1, r1)
        rec2 = self.audit.record_execution("req-x", "0805 100nF 50V X7R", ed2, t2, c2, r2)
        summary = self.audit.compare_record_sets([rec1], [rec2])
        self.assertFalse(summary.same_edition_replay)
        self.assertEqual(summary.top1_changed_count, 1)
        self.assertEqual(summary.case_diffs[0].newly_blocked_parts, ("GRM21BR71H104KA01L",))

    def test_query_filter_by_min_blocked_count_and_decision(self) -> None:
        ed, t1, c1, r1 = self._sample_stage_outputs("ed-v1", "h1", blocked_part=None)
        _, t2, c2, r2 = self._sample_stage_outputs("ed-v1", "h1", blocked_part="LM358N")
        self.audit.record_execution("r-clean", "0805 100nF", ed, t1, c1, r1)
        self.audit.record_execution("r-block", "LM358N", ed, t2, c2, r2)
        blocked_only = self.audit.query(AuditQueryFilter(min_blocked_count=1, decision="ACCEPT"))
        self.assertEqual(len(blocked_only), 1)
        self.assertEqual(blocked_only[0].request_id, "r-block")

    def test_empty_replay_comparison_succeeds(self) -> None:
        summary = self.audit.compare_record_sets([], [])
        self.assertEqual(summary.total_replayed, 0)
        self.assertTrue(summary.deterministic_verified)

    def test_mismatched_replay_lengths_raise_value_error(self) -> None:
        ed, tree, comp, rank = self._sample_stage_outputs("ed-v1", "h1")
        rec = self.audit.record_execution("req-1", "0805 100nF", ed, tree, comp, rank)
        with self.assertRaises(ValueError):
            self.audit.compare_record_sets([rec], [])


if __name__ == "__main__":
    unittest.main()
