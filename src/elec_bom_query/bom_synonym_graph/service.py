"""Edition-pool service facade for synonym graph compilation, cycle checks, and cached beam search.

Dual-edition gray release (M8): instead of binding one compiled graph at a time (which forces a
full Tarjan/adjacency recompile whenever canary traffic alternates old/new editions), this service
keeps a bounded LRU pool of per-edition compiled graphs, each with its own rewrite-result cache.
The two live routing editions stay resident and warm; a third edition deterministically evicts the
LRU slot, so memory never grows past ``max_resident_editions`` compiled graphs.
"""

from __future__ import annotations

from dataclasses import replace

from ..core.edition_pool import EditionArtifactPool
from ..lexicon_release_ctrl.contracts import EditionSnapshot
from ..package_normalizer.contracts import NormalizedPartQuery
from .contracts import CacheTelemetry, CycleReport, GraphSearchConfig, RewriteTreeResult
from .graph_engine import CompiledSynonymGraph, expand_rewrite_tree


class BomSynonymGraphService:
    """Manages a bounded pool of edition-scoped compiled synonym graphs and caches (TRAP-54/56/61)."""

    def __init__(self, config: GraphSearchConfig | None = None) -> None:
        self._config = config or GraphSearchConfig()
        self._pool = EditionArtifactPool[CompiledSynonymGraph](
            compile_fn=CompiledSynonymGraph,
            max_resident_editions=self._config.max_resident_editions,
            max_cache_entries_per_edition=self._config.cache_max_entries,
            pool_name="bom_synonym_graph",
        )

    @property
    def config(self) -> GraphSearchConfig:
        return self._config

    @property
    def pool(self) -> EditionArtifactPool[CompiledSynonymGraph]:
        return self._pool

    def on_routing_changed(self) -> int:
        """Advance the routing epoch after a canary/rollback switch (TRAP-61 stale-result purge)."""
        return self._pool.advance_routing_epoch()

    def withdraw_edition(self, edition: EditionSnapshot) -> bool:
        """Immediately release a withdrawn edition's compiled graph and all its cached rewrites."""
        return self._pool.invalidate_edition(edition)

    def _query_cache_key(self, edition: EditionSnapshot, query: NormalizedPartQuery) -> tuple:
        spec_sig = "|".join(
            [
                ",".join(query.lookup_seeds),
                query.package_spec.canonical_code if query.package_spec else "",
                f"{query.voltage_v:.4g}" if query.voltage_v is not None else "",
                query.dielectric,
                query.temp_spec.grade.value if query.temp_spec else "UNKNOWN",
            ]
        )
        return (edition.edition_id, edition.config_hash, spec_sig)

    def expand(self, query: NormalizedPartQuery, edition: EditionSnapshot) -> RewriteTreeResult:
        """Expand normalized query seeds into a bounded, cycle-free rewrite tree for one edition."""
        slot = self._pool.get_slot(edition)
        graph = slot.artifact
        cache_key = self._query_cache_key(edition, query)
        cached = self._pool.read_cached(edition, cache_key)
        if cached is not None:
            return replace(cached, cache_hit=True)

        result = expand_rewrite_tree(graph, query, self._config)
        self._pool.write_cached(edition, cache_key, result)
        return result

    def audit_cycles(self, edition: EditionSnapshot) -> CycleReport:
        """Return the Tarjan SCC cycle report for a lexicon edition."""
        return self._pool.get_slot(edition).artifact.cycle_report

    def cache_telemetry(self) -> CacheTelemetry:
        tel = self._pool.telemetry()
        # Legacy single-binding fields describe the most recently touched resident slot.
        bound_id, bound_hash = self._pool.last_resident_identity()
        return CacheTelemetry(
            bound_edition_id=bound_id,
            bound_config_hash=bound_hash,
            hits=tel.cache_hits,
            misses=tel.cache_misses,
            # TRAP-54: edition drift; TRAP-56: LRU evictions; TRAP-61: routing-epoch cache purges.
            invalidations=tel.drift_purges + tel.routing_epoch_invalidations + tel.evictions,
            entries=tel.total_cache_entries,
            pool=tel.to_dict(),
        )
