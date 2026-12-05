"""Service facade for component package, electrical quantity, and temperature grade normalization."""

from __future__ import annotations

from typing import Iterable

from ..part_tokenizer.contracts import TokenizationResult
from .contracts import NormalizedPartQuery, NormalizerPolicy, TempGrade
from .normalizer import normalize_package, normalize_token_result


class PackageNormalizerService:
    """Normalizes tokenized BOM shorthand queries into canonical electrical specs."""

    def __init__(self, policy: NormalizerPolicy | None = None) -> None:
        self._policy = policy or NormalizerPolicy()

    @property
    def policy(self) -> NormalizerPolicy:
        return self._policy

    def normalize(self, token_result: TokenizationResult) -> NormalizedPartQuery:
        """Convert a TokenizationResult into a NormalizedPartQuery."""
        return normalize_token_result(token_result, self._policy)

    def normalize_batch(self, token_results: Iterable[TokenizationResult]) -> list[NormalizedPartQuery]:
        """Normalize a batch of tokenized queries."""
        return [self.normalize(item) for item in token_results]

    def resolve_package_alias(self, raw_package: str) -> str:
        """Return canonical package code for an individual package token."""
        spec = normalize_package(raw_package)
        return spec.canonical_code if spec else raw_package.strip().upper()

    def equivalence_signature(self, query: NormalizedPartQuery) -> str:
        """Build a stable equivalence key across imperial/metric and SI unit aliases."""
        parts = [query.component_family]
        if query.mpn_candidates:
            parts.append("MPN=" + ",".join(sorted(query.mpn_candidates)))
        if query.package_spec:
            parts.append("PKG=" + query.package_spec.canonical_code)
        if query.primary_quantity:
            parts.append("QTY=" + query.primary_quantity.canonical_display)
        if query.voltage_v is not None:
            parts.append(f"V={query.voltage_v:.4g}")
        if query.dielectric:
            parts.append("DIEL=" + query.dielectric)
        if query.temp_spec and query.temp_spec.grade != TempGrade.UNKNOWN:
            parts.append("TEMP=" + query.temp_spec.grade.value)
        return "|".join(parts)
