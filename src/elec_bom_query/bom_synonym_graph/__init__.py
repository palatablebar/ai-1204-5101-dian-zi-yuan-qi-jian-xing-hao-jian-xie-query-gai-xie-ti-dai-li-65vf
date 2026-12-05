"""M3: Bidirectional alternative-part synonym graph with Tarjan cycle elimination and beam search."""

from .contracts import (
    CacheTelemetry,
    CycleReport,
    GraphEdge,
    GraphSearchConfig,
    RewriteCandidate,
    RewriteNode,
    RewriteTreeResult,
)
from .service import BomSynonymGraphService

__all__ = [
    "BomSynonymGraphService",
    "CacheTelemetry",
    "CycleReport",
    "GraphEdge",
    "GraphSearchConfig",
    "RewriteCandidate",
    "RewriteNode",
    "RewriteTreeResult",
]
