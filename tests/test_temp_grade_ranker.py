"""Unit tests for M5 temp_grade_ranker covering TRAP-31 stable softmax/calibration and TRAP-44 OOD rejection."""

from __future__ import annotations

import math
import unittest

from elec_bom_query.bom_synonym_graph import RewriteCandidate
from elec_bom_query.eol_compliance_gate import (
    ComplianceEvaluationResult,
    ComplianceStatus,
    EvaluatedCandidate,
    InterceptDecision,
)
from elec_bom_query.package_normalizer import PackageNormalizerService
from elec_bom_query.part_tokenizer import PartTokenizerService
from elec_bom_query.temp_grade_ranker import (
    RankerConfig,
    RankingDecision,
    TempGradeRankerService,
)


class TestTempGradeRanker(unittest.TestCase):
    def setUp(self) -> None:
        self.tok = PartTokenizerService()
        self.norm = PackageNormalizerService()
        self.ranker = TempGradeRankerService(RankerConfig())

    def test_trap31_extreme_logits_softmax_numerical_stability(self) -> None:
        """TRAP-31: Extreme magnitude logits (±1500) never overflow or yield NaN; sum(probs)==1.0."""
        huge = self.ranker.softmax_probabilities([1500.0, 1499.0, 1495.0], temperature=1.0)
        tiny = self.ranker.softmax_probabilities([-1500.0, -1502.0, -1510.0], temperature=0.5)
        for dist in (huge, tiny):
            self.assertTrue(all(math.isfinite(p) and 0.0 <= p <= 1.0 for p in dist))
            self.assertAlmostEqual(sum(dist), 1.0, places=9)
            self.assertGreater(dist[0], dist[1])

    def test_trap31_temperature_calibration_reduces_overconfident_nll(self) -> None:
        """TRAP-31: Post-hoc temperature fitting improves NLL & ECE on overconfident logits."""
        val_logits = [
            [6.0, 2.0, 0.5],
            [5.5, 4.0, 0.2],
            [2.0, 5.2, 0.1],
            [4.8, 3.9, 0.3],
            [3.5, 4.9, 0.4],
            [5.0, 3.8, 0.2],
        ]
        # Half of the close calls actually belong to index 1, so raw T=1.0 is overconfident
        val_labels = [0, 1, 1, 1, 1, 0]
        metrics = self.ranker.calibrate_temperature(val_logits, val_labels)
        self.assertGreater(metrics.fitted_temperature, 1.0)
        self.assertLessEqual(metrics.nll_after, metrics.nll_before)
        self.assertLessEqual(metrics.brier_after, 1.0)

    def test_trap44_single_weak_candidate_rejected_as_ood_despite_softmax_one(self) -> None:
        """TRAP-44: Single weak candidate has softmax=1.0 yet must be rejected via energy/max_logit OOD gate."""
        q = self.norm.normalize(self.tok.tokenize("UNKNOWNPART99 随意闲聊词句"))
        weak_cand = EvaluatedCandidate(
            candidate=RewriteCandidate(
                part_code="UNKNOWNPART99",
                cumulative_weight=0.15,
                best_depth=3,
                relation="WEAK",
                temp_grade="COMMERCIAL",
            ),
            status=ComplianceStatus.ACTIVE,
            decision=InterceptDecision.ALLOW,
        )
        comp = ComplianceEvaluationResult(
            edition_id="ed-1",
            config_hash="h1",
            evaluated_at_utc="2026-06-01T00:00:00Z",
            passed_candidates=(weak_cand,),
        )
        res = self.ranker.rank(comp, q)
        self.assertEqual(res.decision, RankingDecision.REJECT_OOD)
        self.assertTrue(res.ood_assessment.is_ood)
        self.assertEqual(res.top_candidate, "")
        self.assertGreater(len(res.ood_assessment.reasons), 0)

    def test_trap44_empty_candidates_rejected_as_ood(self) -> None:
        """TRAP-44: Non-electronic OOD text with zero surviving candidates cleanly returns REJECT_OOD."""
        q = self.norm.normalize(self.tok.tokenize("请帮我订一份午饭和两杯美式咖啡"))
        comp = ComplianceEvaluationResult(
            edition_id="ed-1",
            config_hash="h1",
            evaluated_at_utc="2026-06-01T00:00:00Z",
            passed_candidates=(),
        )
        res = self.ranker.rank(comp, q)
        self.assertEqual(res.decision, RankingDecision.REJECT_OOD)
        self.assertIn("no_compliant_candidates", res.ood_assessment.reasons)

    def test_automotive_temp_grade_beats_commercial_grade_candidate(self) -> None:
        q = self.norm.normalize(self.tok.tokenize("0805 100nF 50V X7R -40~125℃"))
        c_auto = EvaluatedCandidate(
            candidate=RewriteCandidate(
                part_code="CL21B104KBCNNNC",
                cumulative_weight=0.92,
                best_depth=1,
                relation="EQUIVALENT_MLCC",
                package="0805",
                temp_grade="AUTOMOTIVE_G1",
            ),
            status=ComplianceStatus.ACTIVE,
            decision=InterceptDecision.ALLOW,
        )
        c_comm = EvaluatedCandidate(
            candidate=RewriteCandidate(
                part_code="COMM_CAP_0805",
                cumulative_weight=0.95,
                best_depth=1,
                relation="EQUIVALENT_MLCC",
                package="0805",
                temp_grade="COMMERCIAL",
            ),
            status=ComplianceStatus.ACTIVE,
            decision=InterceptDecision.ALLOW,
        )
        comp = ComplianceEvaluationResult(
            edition_id="ed-1",
            config_hash="h1",
            evaluated_at_utc="2026-06-01T00:00:00Z",
            passed_candidates=(c_comm, c_auto),
        )
        res = self.ranker.rank(comp, q)
        self.assertEqual(res.decision, RankingDecision.ACCEPT)
        self.assertEqual(res.top_candidate, "CL21B104KBCNNNC")
        self.assertTrue(res.candidates[0].temp_grade_compatible)
        self.assertFalse(res.candidates[1].temp_grade_compatible)

    def test_nrnd_warning_penalizes_legacy_candidate(self) -> None:
        q = self.norm.normalize(self.tok.tokenize("AMS1117-3.3 SOT223 -40~125℃"))
        c_nrnd = EvaluatedCandidate(
            candidate=RewriteCandidate("AMS1117-3.3", 1.0, 0, "DIRECT", "SOT-223", "AUTOMOTIVE_G1", is_direct_seed=True),
            status=ComplianceStatus.NRND,
            decision=InterceptDecision.WARN,
        )
        c_active = EvaluatedCandidate(
            candidate=RewriteCandidate("NCP1117ST33T3G", 0.92, 1, "LDO_ALT", "SOT-223", "AUTOMOTIVE_G1"),
            status=ComplianceStatus.ACTIVE,
            decision=InterceptDecision.ALLOW,
        )
        comp = ComplianceEvaluationResult("ed-1", "h1", "2026-06-01T00:00:00Z", (c_nrnd, c_active))
        res = self.ranker.rank(comp, q)
        self.assertEqual(res.candidates[0].part_code, "NCP1117ST33T3G")

    def test_ambiguous_tie_triggers_abstain_low_confidence(self) -> None:
        q = self.norm.normalize(self.tok.tokenize("0805 100nF 50V X7R"))
        c1 = EvaluatedCandidate(
            candidate=RewriteCandidate("PART_A", 0.90, 1, "ALT", "0805", "INDUSTRIAL"),
            status=ComplianceStatus.ACTIVE,
            decision=InterceptDecision.ALLOW,
        )
        c2 = EvaluatedCandidate(
            candidate=RewriteCandidate("PART_B", 0.90, 1, "ALT", "0805", "INDUSTRIAL"),
            status=ComplianceStatus.ACTIVE,
            decision=InterceptDecision.ALLOW,
        )
        comp = ComplianceEvaluationResult("ed-1", "h1", "2026-06-01T00:00:00Z", (c1, c2))
        res = self.ranker.rank(comp, q)
        self.assertEqual(res.decision, RankingDecision.ABSTAIN_LOW_CONFIDENCE)
        self.assertAlmostEqual(res.top_margin, 0.0, places=6)


if __name__ == "__main__":
    unittest.main()
