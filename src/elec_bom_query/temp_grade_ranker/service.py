"""Service facade for temperature-scaled candidate ranking, calibration, and OOD assessment."""

from __future__ import annotations

from dataclasses import replace
from typing import Sequence

from ..eol_compliance_gate.contracts import ComplianceEvaluationResult
from ..lexicon_release_ctrl.contracts import EditionSnapshot
from ..package_normalizer.contracts import NormalizedPartQuery
from .calibration import fit_temperature_scaling, rank_and_assess_ood, stable_softmax
from .contracts import CalibrationMetrics, RankerConfig, RankingResult


class TempGradeRankerService:
    """Applies edition-scoped temperature scaling and OOD rejection to compliant BOM candidates."""

    def __init__(self, config: RankerConfig | None = None) -> None:
        self._base_config = config or RankerConfig()

    @property
    def config(self) -> RankerConfig:
        return self._base_config

    def _effective_config(self, edition: EditionSnapshot | None) -> RankerConfig:
        if edition is None:
            return self._base_config
        pol = edition.payload.ranker_policy
        return replace(
            self._base_config,
            temperature=pol.temperature,
            min_raw_logit=pol.min_raw_logit,
            max_free_energy=pol.max_free_energy,
            min_token_coverage=pol.min_token_coverage,
            min_accept_probability=pol.min_accept_probability,
        )

    def rank(
        self,
        compliance_result: ComplianceEvaluationResult,
        query: NormalizedPartQuery,
        edition: EditionSnapshot | None = None,
    ) -> RankingResult:
        """Rank compliant candidates under the active edition's calibration policy."""
        cfg = self._effective_config(edition)
        return rank_and_assess_ood(
            evaluated=compliance_result.passed_candidates,
            query=query,
            config=cfg,
        )

    def calibrate_temperature(
        self,
        logits_batch: Sequence[Sequence[float]],
        labels: Sequence[int],
    ) -> CalibrationMetrics:
        """Fit optimal post-hoc temperature on labeled validation logits."""
        return fit_temperature_scaling(
            logits_batch=logits_batch,
            labels=labels,
            min_t=self._base_config.min_temperature,
            max_t=self._base_config.max_temperature,
        )

    def softmax_probabilities(self, logits: Sequence[float], temperature: float | None = None) -> list[float]:
        """Expose numerically stable temperature-scaled softmax for diagnostics and API callers."""
        t = self._base_config.temperature if temperature is None else temperature
        return stable_softmax(logits, temperature=t)
