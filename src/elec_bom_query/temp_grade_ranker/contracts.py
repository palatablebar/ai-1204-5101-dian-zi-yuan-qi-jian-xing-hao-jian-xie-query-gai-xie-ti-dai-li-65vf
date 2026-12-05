"""Public contracts for temperature-scaled candidate ranking, calibration metrics, and OOD checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class RankingDecision(str, Enum):
    """Final confidence decision for a BOM rewrite query."""

    ACCEPT = "ACCEPT"
    ABSTAIN_LOW_CONFIDENCE = "ABSTAIN_LOW_CONFIDENCE"
    REJECT_OOD = "REJECT_OOD"


@dataclass(frozen=True)
class RankerConfig:
    """Hyperparameters for logit scoring, temperature scaling, and OOD rejection."""

    temperature: float = 1.35
    min_temperature: float = 0.1
    max_temperature: float = 12.0
    min_raw_logit: float = 0.85
    max_free_energy: float = -0.45
    min_token_coverage: float = 0.35
    min_accept_probability: float = 0.38
    min_margin_for_accept: float = 0.05
    temp_grade_mismatch_penalty: float = 2.4
    nrnd_warning_penalty: float = 0.9
    package_match_bonus: float = 0.75

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "RankerConfig":
        if not data:
            return cls()
        return cls(
            temperature=float(data.get("temperature", 1.35)),
            min_temperature=max(0.01, float(data.get("min_temperature", 0.1))),
            max_temperature=max(1.0, float(data.get("max_temperature", 12.0))),
            min_raw_logit=float(data.get("min_raw_logit", 0.85)),
            max_free_energy=float(data.get("max_free_energy", -0.45)),
            min_token_coverage=float(data.get("min_token_coverage", 0.35)),
            min_accept_probability=float(data.get("min_accept_probability", 0.38)),
            min_margin_for_accept=float(data.get("min_margin_for_accept", 0.05)),
            temp_grade_mismatch_penalty=float(data.get("temp_grade_mismatch_penalty", 2.4)),
            nrnd_warning_penalty=float(data.get("nrnd_warning_penalty", 0.9)),
            package_match_bonus=float(data.get("package_match_bonus", 0.75)),
        )


@dataclass(frozen=True)
class RankedCandidate:
    """Single compliant rewrite candidate with raw logit, calibrated probability, and temp grade verdict."""

    rank: int
    part_code: str
    raw_logit: float
    calibrated_probability: float
    temp_grade: str
    temp_grade_compatible: bool
    compliance_status: str
    package: str
    lineage_path: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "part_code": self.part_code,
            "raw_logit": round(self.raw_logit, 6),
            "calibrated_probability": round(self.calibrated_probability, 6),
            "temp_grade": self.temp_grade,
            "temp_grade_compatible": self.temp_grade_compatible,
            "compliance_status": self.compliance_status,
            "package": self.package,
            "lineage_path": list(self.lineage_path),
        }


@dataclass(frozen=True)
class OodAssessment:
    """Energy- and coverage-based out-of-distribution diagnostic summary (TRAP-44)."""

    is_ood: bool
    free_energy: float
    max_raw_logit: float
    normalized_entropy: float
    token_coverage_ratio: float
    reasons: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_ood": self.is_ood,
            "free_energy": round(self.free_energy, 6),
            "max_raw_logit": round(self.max_raw_logit, 6),
            "normalized_entropy": round(self.normalized_entropy, 6),
            "token_coverage_ratio": round(self.token_coverage_ratio, 4),
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class CalibrationMetrics:
    """Validation calibration summary produced by temperature fitting."""

    fitted_temperature: float
    nll_before: float
    nll_after: float
    ece_before: float
    ece_after: float
    brier_after: float
    sample_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "fitted_temperature": round(self.fitted_temperature, 6),
            "nll_before": round(self.nll_before, 6),
            "nll_after": round(self.nll_after, 6),
            "ece_before": round(self.ece_before, 6),
            "ece_after": round(self.ece_after, 6),
            "brier_after": round(self.brier_after, 6),
            "sample_count": self.sample_count,
        }


@dataclass(frozen=True)
class RankingResult:
    """Complete calibrated ranking output for one BOM query."""

    decision: RankingDecision
    temperature_used: float
    top_candidate: str
    top_probability: float
    top_margin: float
    candidates: tuple[RankedCandidate, ...]
    ood_assessment: OodAssessment

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision.value,
            "temperature_used": round(self.temperature_used, 6),
            "top_candidate": self.top_candidate,
            "top_probability": round(self.top_probability, 6),
            "top_margin": round(self.top_margin, 6),
            "candidates": [c.to_dict() for c in self.candidates],
            "ood_assessment": self.ood_assessment.to_dict(),
        }
