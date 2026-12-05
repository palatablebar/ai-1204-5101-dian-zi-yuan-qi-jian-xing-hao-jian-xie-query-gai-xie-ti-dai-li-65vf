"""Numerically stable softmax, temperature scaling calibration, and energy-based OOD detection."""

from __future__ import annotations

import math
from typing import Sequence

from ..eol_compliance_gate.contracts import ComplianceStatus, EvaluatedCandidate
from ..package_normalizer.contracts import NormalizedPartQuery, TempGrade
from .contracts import (
    CalibrationMetrics,
    OodAssessment,
    RankedCandidate,
    RankerConfig,
    RankingDecision,
    RankingResult,
)


def clamp_temperature(temperature: float, min_t: float = 0.1, max_t: float = 12.0) -> float:
    """Validate and clamp temperature parameter to a strictly positive finite interval (TRAP-31)."""
    if not isinstance(temperature, (int, float)) or math.isnan(temperature) or math.isinf(temperature):
        return 1.0
    return max(min_t, min(max_t, float(temperature)))


def stable_logsumexp(values: Sequence[float]) -> float:
    """Compute log(sum(exp(x_i))) without overflow or underflow using max-shift (TRAP-31)."""
    if not values:
        return float("-inf")
    cleaned = [float(v) for v in values if not math.isnan(v)]
    if not cleaned:
        return float("-inf")
    max_v = max(cleaned)
    if math.isinf(max_v):
        return max_v
    acc = sum(math.exp(v - max_v) for v in cleaned)
    return max_v + math.log(acc)


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute numerically stable temperature-scaled softmax probabilities (TRAP-31)."""
    if not logits:
        return []
    temp = clamp_temperature(temperature, min_t=1e-4, max_t=1e4)
    scaled = [float(x) / temp for x in logits]
    lse = stable_logsumexp(scaled)
    probs = [math.exp(z - lse) for z in scaled]
    total = sum(probs)
    if total <= 0.0 or math.isnan(total) or math.isinf(total):
        return [1.0 / len(probs)] * len(probs)
    return [p / total for p in probs]


def compute_normalized_entropy(probs: Sequence[float]) -> float:
    """Compute Shannon entropy normalized to [0, 1]. Single-candidate entropy returns 0.0."""
    n = len(probs)
    if n <= 1:
        return 0.0
    entropy = 0.0
    for p in probs:
        if p > 1e-15:
            entropy -= p * math.log(p)
    return max(0.0, min(1.0, entropy / math.log(n)))


def compute_ece(
    confidences: Sequence[float],
    correct_flags: Sequence[bool],
    num_bins: int = 10,
) -> float:
    """Compute Expected Calibration Error (ECE) over equal-width confidence bins."""
    n = len(confidences)
    if n == 0 or len(correct_flags) != n:
        return 0.0
    bins = max(2, int(num_bins))
    ece = 0.0
    for b in range(bins):
        low = b / bins
        high = (b + 1) / bins
        idxs = [
            i for i, c in enumerate(confidences)
            if (low <= c <= high if b == bins - 1 else low <= c < high)
        ]
        if not idxs:
            continue
        avg_conf = sum(confidences[i] for i in idxs) / len(idxs)
        avg_acc = sum(1.0 if correct_flags[i] else 0.0 for i in idxs) / len(idxs)
        ece += (len(idxs) / n) * abs(avg_acc - avg_conf)
    return ece


def compute_brier_score(probs_list: Sequence[Sequence[float]], labels: Sequence[int]) -> float:
    """Compute multiclass Brier score over calibrated probability distributions."""
    n = len(probs_list)
    if n == 0 or len(labels) != n:
        return 0.0
    total = 0.0
    for probs, label in zip(probs_list, labels):
        for idx, p in enumerate(probs):
            target = 1.0 if idx == label else 0.0
            total += (p - target) ** 2
    return total / n


def _mean_nll(logits_batch: Sequence[Sequence[float]], labels: Sequence[int], temperature: float) -> float:
    total = 0.0
    for logits, label in zip(logits_batch, labels):
        probs = stable_softmax(logits, temperature)
        p_true = max(1e-12, probs[label])
        total -= math.log(p_true)
    return total / max(1, len(labels))


def fit_temperature_scaling(
    logits_batch: Sequence[Sequence[float]],
    labels: Sequence[int],
    min_t: float = 0.1,
    max_t: float = 12.0,
) -> CalibrationMetrics:
    """Fit post-hoc temperature scalar minimizing validation NLL via grid + golden-section search."""
    n = len(logits_batch)
    if n == 0 or len(labels) != n:
        return CalibrationMetrics(1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0)

    before_probs = [stable_softmax(row, 1.0) for row in logits_batch]
    before_confs = [max(p) for p in before_probs]
    before_correct = [p.index(max(p)) == y for p, y in zip(before_probs, labels)]
    nll_before = _mean_nll(logits_batch, labels, 1.0)
    ece_before = compute_ece(before_confs, before_correct)

    # Coarse log-spaced grid scan followed by golden-section refinement
    grid_points = 40
    log_lo = math.log(min_t)
    log_hi = math.log(max_t)
    best_t = 1.0
    best_loss = nll_before
    grid_ts = [math.exp(log_lo + (log_hi - log_lo) * i / (grid_points - 1)) for i in range(grid_points)]
    best_idx = 0
    for idx, t in enumerate(grid_ts):
        loss = _mean_nll(logits_batch, labels, t)
        if loss < best_loss:
            best_loss = loss
            best_t = t
            best_idx = idx

    left = grid_ts[max(0, best_idx - 1)]
    right = grid_ts[min(grid_points - 1, best_idx + 1)]
    phi = (math.sqrt(5.0) - 1.0) / 2.0
    for _ in range(28):
        m1 = right - phi * (right - left)
        m2 = left + phi * (right - left)
        if _mean_nll(logits_batch, labels, m1) < _mean_nll(logits_batch, labels, m2):
            right = m2
        else:
            left = m1
    fitted_t = clamp_temperature((left + right) / 2.0, min_t=min_t, max_t=max_t)

    after_probs = [stable_softmax(row, fitted_t) for row in logits_batch]
    after_confs = [max(p) for p in after_probs]
    after_correct = [p.index(max(p)) == y for p, y in zip(after_probs, labels)]
    nll_after = _mean_nll(logits_batch, labels, fitted_t)
    ece_after = compute_ece(after_confs, after_correct)
    brier_after = compute_brier_score(after_probs, labels)

    return CalibrationMetrics(
        fitted_temperature=fitted_t,
        nll_before=nll_before,
        nll_after=nll_after,
        ece_before=ece_before,
        ece_after=ece_after,
        brier_after=brier_after,
        sample_count=n,
    )


def _parse_temp_grade(name: str) -> TempGrade:
    try:
        return TempGrade(name.upper())
    except ValueError:
        return TempGrade.UNKNOWN


def score_candidate_logit(
    item: EvaluatedCandidate,
    query: NormalizedPartQuery,
    config: RankerConfig,
) -> tuple[float, bool]:
    """Compute pre-softmax domain logit combining graph weight, temp grade, package, and compliance."""
    cand = item.candidate
    # Base score derived from cumulative synonym path weight and hop depth
    base_logit = 2.6 * cand.cumulative_weight - 0.18 * cand.best_depth
    if cand.is_direct_seed:
        # Unbacked direct seed without graph corroboration gets modest prior unless backed by specs
        base_logit += 0.25 if query.package_spec or query.primary_quantity else -0.15

    # Package match bonus
    if query.package_spec and cand.package:
        if cand.package == query.package_spec.canonical_code:
            base_logit += config.package_match_bonus
        elif query.package_spec.package_family == "SMD_CHIP":
            base_logit -= 1.2

    # Temperature grade sufficiency check (automotive >= industrial >= commercial)
    cand_grade = _parse_temp_grade(cand.temp_grade)
    req_grade = query.temp_spec.grade if query.temp_spec else TempGrade.UNKNOWN
    temp_compatible = True
    if req_grade != TempGrade.UNKNOWN and cand_grade != TempGrade.UNKNOWN:
        if cand_grade.severity_rank >= req_grade.severity_rank:
            base_logit += 0.45
        else:
            temp_compatible = False
            gap = req_grade.severity_rank - cand_grade.severity_rank
            base_logit -= config.temp_grade_mismatch_penalty * gap

    if item.status == ComplianceStatus.NRND:
        base_logit -= config.nrnd_warning_penalty

    return base_logit, temp_compatible


def rank_and_assess_ood(
    evaluated: Sequence[EvaluatedCandidate],
    query: NormalizedPartQuery,
    config: RankerConfig,
    temperature_override: float | None = None,
) -> RankingResult:
    """Rank compliant candidates with temperature scaling and energy-based OOD rejection (TRAP-31, TRAP-44)."""
    temp = clamp_temperature(
        temperature_override if temperature_override is not None else config.temperature,
        min_t=config.min_temperature,
        max_t=config.max_temperature,
    )

    if not evaluated:
        reasons = ["no_compliant_candidates"]
        if query.token_coverage_ratio < config.min_token_coverage:
            reasons.append("low_token_coverage")
        return RankingResult(
            decision=RankingDecision.REJECT_OOD,
            temperature_used=temp,
            top_candidate="",
            top_probability=0.0,
            top_margin=0.0,
            candidates=tuple(),
            ood_assessment=OodAssessment(
                is_ood=True,
                free_energy=999.0,
                max_raw_logit=float("-inf"),
                normalized_entropy=1.0,
                token_coverage_ratio=query.token_coverage_ratio,
                reasons=tuple(reasons),
            ),
        )

    scored_rows: list[tuple[EvaluatedCandidate, float, bool]] = []
    for item in evaluated:
        logit, temp_ok = score_candidate_logit(item, query, config)
        scored_rows.append((item, logit, temp_ok))

    logits = [row[1] for row in scored_rows]
    probs = stable_softmax(logits, temperature=temp)
    free_energy = -temp * stable_logsumexp([x / temp for x in logits])
    max_raw_logit = max(logits)
    norm_entropy = compute_normalized_entropy(probs)

    zipped = sorted(
        zip(scored_rows, probs),
        key=lambda pair: (-pair[1], -pair[0][1], pair[0][0].candidate.part_code),
    )

    ranked: list[RankedCandidate] = []
    for idx, ((item, logit, temp_ok), prob) in enumerate(zipped, 1):
        ranked.append(
            RankedCandidate(
                rank=idx,
                part_code=item.candidate.part_code,
                raw_logit=logit,
                calibrated_probability=prob,
                temp_grade=item.candidate.temp_grade,
                temp_grade_compatible=temp_ok,
                compliance_status=item.status.value,
                package=item.candidate.package,
                lineage_path=item.candidate.lineage_path,
            )
        )

    # TRAP-44: OOD rejection decoupled from post-softmax normalization (guards 1-candidate softmax=1.0 trap)
    ood_reasons: list[str] = []
    if query.token_coverage_ratio < config.min_token_coverage:
        ood_reasons.append(f"token_coverage_below_{config.min_token_coverage:.2f}")
    if max_raw_logit < config.min_raw_logit:
        ood_reasons.append(f"max_logit_below_{config.min_raw_logit:.2f}")
    if free_energy > config.max_free_energy:
        ood_reasons.append(f"free_energy_above_{config.max_free_energy:.2f}")

    is_ood = bool(ood_reasons)
    top_prob = ranked[0].calibrated_probability
    second_prob = ranked[1].calibrated_probability if len(ranked) > 1 else 0.0
    margin = top_prob - second_prob

    if is_ood:
        decision = RankingDecision.REJECT_OOD
    elif top_prob < config.min_accept_probability or (len(ranked) > 1 and margin < config.min_margin_for_accept):
        decision = RankingDecision.ABSTAIN_LOW_CONFIDENCE
    else:
        decision = RankingDecision.ACCEPT

    return RankingResult(
        decision=decision,
        temperature_used=temp,
        top_candidate=ranked[0].part_code if not is_ood else "",
        top_probability=top_prob,
        top_margin=margin,
        candidates=tuple(ranked),
        ood_assessment=OodAssessment(
            is_ood=is_ood,
            free_energy=free_energy,
            max_raw_logit=max_raw_logit,
            normalized_entropy=norm_entropy,
            token_coverage_ratio=query.token_coverage_ratio,
            reasons=tuple(ood_reasons),
        ),
    )
