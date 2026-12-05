"""Edition-pool service facade for EOL/RoHS compliance enforcement and intercept ticket generation.

Dual-edition gray release (M8): compliance rule tables are compiled per edition and kept in the
same bounded LRU residency pool as the synonym graph. Stable + canary rule tables stay resident,
each with an independent verdict cache keyed by edition hash, so withdrawn/rollback editions never
leave stale ALLOW/BLOCK verdicts behind (TRAP-54/61) and alternating queries never recompile.
"""

from __future__ import annotations

from dataclasses import replace

from ..bom_synonym_graph.contracts import RewriteCandidate, RewriteTreeResult
from ..core.edition_pool import EditionArtifactPool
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
    """Enforces versioned EOL/RoHS windows over a bounded pool of edition rule tables (TRAP-54/56/61)."""

    def __init__(self, config: ComplianceGateConfig | None = None) -> None:
        self._config = config or ComplianceGateConfig()
        self._pool = EditionArtifactPool[CompiledComplianceTable](
            compile_fn=CompiledComplianceTable,
            max_resident_editions=self._config.max_resident_editions,
            max_cache_entries_per_edition=self._config.cache_max_entries,
            pool_name="eol_compliance_gate",
        )

    @property
    def config(self) -> ComplianceGateConfig:
        return self._config

    @property
    def pool(self) -> EditionArtifactPool[CompiledComplianceTable]:
        return self._pool

    def on_routing_changed(self) -> int:
        """Advance the routing epoch after a canary/rollback switch (TRAP-61 stale-result purge)."""
        return self._pool.advance_routing_epoch()

    def withdraw_edition(self, edition: EditionSnapshot) -> bool:
        """Immediately release a withdrawn edition's rule table and all its cached verdicts."""
        return self._pool.invalidate_edition(edition)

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
        slot = self._pool.get_slot(edition)
        table = slot.artifact
        eval_dt, parsed_ok = parse_utc_timestamp(eval_time_utc)
        eval_iso = format_utc_iso(eval_dt)
        warnings: list[str] = []
        if eval_time_utc is not None and not parsed_ok:
            warnings.append("invalid_eval_time_fallback_utc")

        part_sig = tuple(f"{c.part_code}:{c.cumulative_weight:.6f}" for c in candidates)
        cache_key = (edition.edition_id, edition.config_hash, eval_iso, part_sig)
        if parsed_ok:
            cached = self._pool.read_cached(edition, cache_key)
            if cached is not None:
                return replace(cached, cache_hit=True)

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
            self._pool.write_cached(edition, cache_key, result)
        return result

    def cache_telemetry(self) -> GateCacheTelemetry:
        tel = self._pool.telemetry()
        bound_id, bound_hash = self._pool.last_resident_identity()
        return GateCacheTelemetry(
            bound_edition_id=bound_id,
            bound_config_hash=bound_hash,
            hits=tel.cache_hits,
            misses=tel.cache_misses,
            # TRAP-54: edition drift; TRAP-56: LRU evictions; TRAP-61: routing-epoch cache purges.
            invalidations=tel.drift_purges + tel.routing_epoch_invalidations + tel.evictions,
            entries=tel.total_cache_entries,
            pool=tel.to_dict(),
        )
