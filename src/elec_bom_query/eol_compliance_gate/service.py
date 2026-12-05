"""Edition-bound service facade for EOL/RoHS compliance enforcement and intercept ticket generation."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import replace

from ..bom_synonym_graph.contracts import RewriteCandidate, RewriteTreeResult
from ..lexicon_release_ctrl.contracts import EditionSnapshot
from .compliance_gate import (
    CompiledComplianceTable,
    evaluate_candidates_against_table,
    format_utc_iso,
    parse_utc_timestamp,
)
from .contracts import (
    ComplianceEvaluationResult,
    ComplianceGateConfig,
    GateCacheTelemetry,
)


class EolComplianceGateService:
    """Enforces versioned EOL/RoHS effective windows and invalidates cache on edition drift (TRAP-54)."""

    def __init__(self, config: ComplianceGateConfig | None = None) -> None:
        self._config = config or ComplianceGateConfig()
        self._table: CompiledComplianceTable | None = None
        self._bound_edition_id: str = ""
        self._bound_config_hash: str = ""
        self._cache: OrderedDict[tuple[str, str, str, tuple[str, ...]], ComplianceEvaluationResult] = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._invalidations = 0

    def _ensure_bound(self, edition: EditionSnapshot) -> CompiledComplianceTable:
        if (
            self._table is None
            or self._bound_edition_id != edition.edition_id
            or self._bound_config_hash != edition.config_hash
        ):
            if self._bound_config_hash:
                self._invalidations += 1
            self._cache.clear()
            self._table = CompiledComplianceTable(edition)
            self._bound_edition_id = edition.edition_id
            self._bound_config_hash = edition.config_hash
        return self._table

    def evaluate_tree(
        self,
        rewrite_tree: RewriteTreeResult,
        edition: EditionSnapshot,
        eval_time_utc: str | None = None,
    ) -> ComplianceEvaluationResult:
        """Evaluate all candidates inside a rewrite tree at a normalized UTC timestamp."""
        return self.evaluate_candidates(
            candidates=rewrite_tree.candidates,
            edition=edition,
            eval_time_utc=eval_time_utc,
        )

    def evaluate_candidates(
        self,
        candidates: tuple[RewriteCandidate, ...],
        edition: EditionSnapshot,
        eval_time_utc: str | None = None,
    ) -> ComplianceEvaluationResult:
        """Evaluate an explicit candidate tuple against versioned EOL/RoHS rules."""
        table = self._ensure_bound(edition)
        eval_dt, parsed_ok = parse_utc_timestamp(eval_time_utc)
        eval_iso = format_utc_iso(eval_dt)
        warnings: list[str] = []
        if eval_time_utc is not None and not parsed_ok:
            warnings.append("invalid_eval_time_fallback_utc")

        part_sig = tuple(f"{c.part_code}:{c.cumulative_weight:.6f}" for c in candidates)
        cache_key = (edition.edition_id, edition.config_hash, eval_iso, part_sig)
        if parsed_ok:
            cached = self._cache.get(cache_key)
            if cached is not None:
                self._cache.move_to_end(cache_key)
                self._hits += 1
                return replace(cached, cache_hit=True)

        self._misses += 1
        passed, blocked, warned = evaluate_candidates_against_table(
            candidates=candidates,
            table=table,
            eval_dt=eval_dt,
            config=self._config,
        )
        result = ComplianceEvaluationResult(
            edition_id=edition.edition_id,
            config_hash=edition.config_hash,
            evaluated_at_utc=eval_iso,
            passed_candidates=tuple(passed),
            blocked_tickets=tuple(blocked),
            warned_tickets=tuple(warned),
            warnings=tuple(warnings),
            cache_hit=False,
        )
        if parsed_ok:
            self._cache[cache_key] = result
            if len(self._cache) > self._config.cache_max_entries:
                self._cache.popitem(last=False)
        return result

    def cache_telemetry(self) -> GateCacheTelemetry:
        return GateCacheTelemetry(
            bound_edition_id=self._bound_edition_id,
            bound_config_hash=self._bound_config_hash,
            hits=self._hits,
            misses=self._misses,
            invalidations=self._invalidations,
            entries=len(self._cache),
        )
