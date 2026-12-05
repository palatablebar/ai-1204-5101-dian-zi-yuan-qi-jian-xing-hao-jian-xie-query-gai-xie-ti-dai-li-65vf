"""Public data contracts for alternative-part synonym graph and beam-search rewrite trees."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class GraphSearchConfig:
    """Bounds controlling beam width, hop depth, decay, electrical drift guards (TRAP-49), and residency."""

    beam_width: int = 6
    max_hops: int = 3
    max_total_candidates: int = 18
    hop_decay: float = 0.86
    min_cumulative_weight: float = 0.25
    enforce_electrical_guard: bool = True
    cache_max_entries: int = 256
    max_resident_editions: int = 2

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "GraphSearchConfig":
        if not data:
            return cls()
        return cls(
            beam_width=max(1, int(data.get("beam_width", 6))),
            max_hops=max(1, int(data.get("max_hops", 3))),
            max_total_candidates=max(1, int(data.get("max_total_candidates", 18))),
            hop_decay=max(0.1, min(1.0, float(data.get("hop_decay", 0.86)))),
            min_cumulative_weight=max(0.0, min(1.0, float(data.get("min_cumulative_weight", 0.25)))),
            enforce_electrical_guard=bool(data.get("enforce_electrical_guard", True)),
            cache_max_entries=max(8, int(data.get("cache_max_entries", 256))),
            max_resident_editions=max(1, int(data.get("max_resident_editions", 2))),
        )


@dataclass(frozen=True)
class GraphEdge:
    """Compiled directed edge inside the active lexicon synonym graph."""

    source: str
    target: str
    weight: float
    relation: str
    package: str = ""
    temp_grade: str = "UNKNOWN"
    voltage_v: float = 0.0
    dielectric: str = ""
    is_reverse_synthesized: bool = False


@dataclass(frozen=True)
class CycleReport:
    """Tarjan SCC cycle analysis result for the compiled synonym graph (TRAP-20)."""

    scc_cycles: tuple[tuple[str, ...], ...] = field(default_factory=tuple)
    cycle_edge_count: int = 0
    total_nodes: int = 0
    total_edges: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "scc_cycles": [list(comp) for comp in self.scc_cycles],
            "cycle_count": len(self.scc_cycles),
            "cycle_edge_count": self.cycle_edge_count,
            "total_nodes": self.total_nodes,
            "total_edges": self.total_edges,
        }


@dataclass(frozen=True)
class RewriteNode:
    """Single node inside the expanded rewrite tree recording lineage and hop weight."""

    node_id: str
    part_code: str
    parent_part: str
    depth: int
    edge_weight: float
    cumulative_weight: float
    relation: str
    package: str = ""
    temp_grade: str = "UNKNOWN"
    voltage_v: float = 0.0
    dielectric: str = ""
    path: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "part_code": self.part_code,
            "parent_part": self.parent_part,
            "depth": self.depth,
            "edge_weight": round(self.edge_weight, 6),
            "cumulative_weight": round(self.cumulative_weight, 6),
            "relation": self.relation,
            "package": self.package,
            "temp_grade": self.temp_grade,
            "voltage_v": self.voltage_v,
            "dielectric": self.dielectric,
            "path": list(self.path),
        }


@dataclass(frozen=True)
class RewriteCandidate:
    """Deduplicated candidate part derived from the highest-scoring rewrite path."""

    part_code: str
    cumulative_weight: float
    best_depth: int
    relation: str
    package: str = ""
    temp_grade: str = "UNKNOWN"
    voltage_v: float = 0.0
    dielectric: str = ""
    lineage_path: tuple[str, ...] = field(default_factory=tuple)
    is_direct_seed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "part_code": self.part_code,
            "cumulative_weight": round(self.cumulative_weight, 6),
            "best_depth": self.best_depth,
            "relation": self.relation,
            "package": self.package,
            "temp_grade": self.temp_grade,
            "voltage_v": self.voltage_v,
            "dielectric": self.dielectric,
            "lineage_path": list(self.lineage_path),
            "is_direct_seed": self.is_direct_seed,
        }


@dataclass(frozen=True)
class CacheTelemetry:
    """Edition-bound cache hit/miss and invalidation counters (TRAP-54) plus dual-edition pool view."""

    bound_edition_id: str
    bound_config_hash: str
    hits: int
    misses: int
    invalidations: int
    entries: int
    pool: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "bound_edition_id": self.bound_edition_id,
            "bound_config_hash": self.bound_config_hash,
            "hits": self.hits,
            "misses": self.misses,
            "invalidations": self.invalidations,
            "entries": self.entries,
            "pool": self.pool,
        }


@dataclass(frozen=True)
class RewriteTreeResult:
    """Complete output of bounded synonym graph expansion for one normalized query."""

    edition_id: str
    config_hash: str
    seeds: tuple[str, ...]
    tree_nodes: tuple[RewriteNode, ...]
    candidates: tuple[RewriteCandidate, ...]
    cycle_breaks: int
    pruned_by_beam: int
    pruned_by_electrical_guard: int
    cache_hit: bool
    cycle_report: CycleReport

    def to_dict(self) -> dict[str, Any]:
        return {
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "seeds": list(self.seeds),
            "tree_nodes": [n.to_dict() for n in self.tree_nodes],
            "candidates": [c.to_dict() for c in self.candidates],
            "cycle_breaks": self.cycle_breaks,
            "pruned_by_beam": self.pruned_by_beam,
            "pruned_by_electrical_guard": self.pruned_by_electrical_guard,
            "cache_hit": self.cache_hit,
            "cycle_report": self.cycle_report.to_dict(),
        }
