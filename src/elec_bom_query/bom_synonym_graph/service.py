"""Edition-aware service facade for synonym graph compilation, cycle checks, and cached beam search."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import replace

from ..lexicon_release_ctrl.contracts import EditionSnapshot
from ..package_normalizer.contracts import NormalizedPartQuery
from .contracts import CacheTelemetry, CycleReport, GraphSearchConfig, RewriteTreeResult
from .graph_engine import CompiledSynonymGraph, expand_rewrite_tree


class BomSynonymGraphService:
    """Manages compiled synonym graphs and edition-hash-bound expansion caching (TRAP-54)."""

    def __init__(self, config: GraphSearchConfig | None = None) -> None:
        self._config = config or GraphSearchConfig()
        self._compiled_graph: CompiledSynonymGraph | None = None
        self._bound_edition_id: str = ""
        self._bound_config_hash: str = ""
        self._cache: OrderedDict[tuple[str, str, str], RewriteTreeResult] = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._invalidations = 0

    @property
    def config(self) -> GraphSearchConfig:
        return self._config

    def _ensure_bound(self, edition: EditionSnapshot) -> CompiledSynonymGraph:
        """Recompile graph and flush stale rewrite cache whenever edition_id or config_hash shifts."""
        if (
            self._compiled_graph is None
            or self._bound_edition_id != edition.edition_id
            or self._bound_config_hash != edition.config_hash
        ):
            if self._bound_config_hash:
                self._invalidations += 1
            self._cache.clear()
            self._compiled_graph = CompiledSynonymGraph(edition)
            self._bound_edition_id = edition.edition_id
            self._bound_config_hash = edition.config_hash
        return self._compiled_graph

    def _query_cache_key(self, edition: EditionSnapshot, query: NormalizedPartQuery) -> tuple[str, str, str]:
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
        """Expand normalized query seeds into a bounded, cycle-free rewrite tree."""
        graph = self._ensure_bound(edition)
        cache_key = self._query_cache_key(edition, query)
        cached = self._cache.get(cache_key)
        if cached is not None:
            self._cache.move_to_end(cache_key)
            self._hits += 1
            return replace(cached, cache_hit=True)

        self._misses += 1
        result = expand_rewrite_tree(graph, query, self._config)
        self._cache[cache_key] = result
        if len(self._cache) > self._config.cache_max_entries:
            self._cache.popitem(last=False)
        return result

    def audit_cycles(self, edition: EditionSnapshot) -> CycleReport:
        """Return the Tarjan SCC cycle report for a lexicon edition."""
        graph = self._ensure_bound(edition)
        return graph.cycle_report

    def cache_telemetry(self) -> CacheTelemetry:
        return CacheTelemetry(
            bound_edition_id=self._bound_edition_id,
            bound_config_hash=self._bound_config_hash,
            hits=self._hits,
            misses=self._misses,
            invalidations=self._invalidations,
            entries=len(self._cache),
        )
