"""Public contracts for EOL/RoHS compliance checks and structured intercept tickets."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ..bom_synonym_graph.contracts import RewriteCandidate


class ComplianceStatus(str, Enum):
    """Lifecycle and regulatory compliance state of an electronic component."""

    ACTIVE = "ACTIVE"
    NRND = "NRND"
    ROHS_RESTRICTED = "ROHS_RESTRICTED"
    EOL = "EOL"
    PROHIBITED = "PROHIBITED"

    @property
    def severity_rank(self) -> int:
        ranks = {
            "ACTIVE": 0,
            "NRND": 1,
            "ROHS_RESTRICTED": 2,
            "EOL": 3,
            "PROHIBITED": 4,
        }
        return ranks[self.value]


class InterceptDecision(str, Enum):
    """Gate action taken for a candidate part."""

    ALLOW = "ALLOW"
    WARN = "WARN"
    BLOCK = "BLOCK"


@dataclass(frozen=True)
class ComplianceGateConfig:
    """Policy governing which statuses block vs warn and cache/residency bounds."""

    block_statuses: tuple[str, ...] = ("EOL", "PROHIBITED", "ROHS_RESTRICTED")
    warn_statuses: tuple[str, ...] = ("NRND",)
    default_rohs_required: bool = True
    cache_max_entries: int = 256
    max_resident_editions: int = 2

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ComplianceGateConfig":
        if not data:
            return cls()
        return cls(
            block_statuses=tuple(str(s).upper() for s in data.get("block_statuses", ["EOL", "PROHIBITED", "ROHS_RESTRICTED"])),
            warn_statuses=tuple(str(s).upper() for s in data.get("warn_statuses", ["NRND"])),
            default_rohs_required=bool(data.get("default_rohs_required", True)),
            cache_max_entries=max(8, int(data.get("cache_max_entries", 256))),
            max_resident_editions=max(1, int(data.get("max_resident_editions", 2))),
        )


@dataclass(frozen=True)
class ComplianceInterceptTicket:
    """Structured intercept ticket emitted when a part triggers an EOL/RoHS/prohibited rule."""

    ticket_id: str
    part_code: str
    rule_id: str
    status: ComplianceStatus
    decision: InterceptDecision
    reason: str
    effective_from_utc: str
    effective_until_utc: str | None
    evaluated_at_utc: str
    edition_id: str
    rohs_compliant: bool
    recommended_replacement: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "part_code": self.part_code,
            "rule_id": self.rule_id,
            "status": self.status.value,
            "decision": self.decision.value,
            "reason": self.reason,
            "effective_from_utc": self.effective_from_utc,
            "effective_until_utc": self.effective_until_utc,
            "evaluated_at_utc": self.evaluated_at_utc,
            "edition_id": self.edition_id,
            "rohs_compliant": self.rohs_compliant,
            "recommended_replacement": self.recommended_replacement,
        }


@dataclass(frozen=True)
class EvaluatedCandidate:
    """Candidate part enriched with its compliance verdict and optional warning ticket."""

    candidate: RewriteCandidate
    status: ComplianceStatus
    decision: InterceptDecision
    matched_rule_id: str = ""
    warning_reason: str = ""
    recommended_replacement: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "part_code": self.candidate.part_code,
            "cumulative_weight": round(self.candidate.cumulative_weight, 6),
            "status": self.status.value,
            "decision": self.decision.value,
            "matched_rule_id": self.matched_rule_id,
            "warning_reason": self.warning_reason,
            "recommended_replacement": self.recommended_replacement,
        }


@dataclass(frozen=True)
class GateCacheTelemetry:
    """Edition-bound compliance gate cache statistics (TRAP-54) plus dual-edition pool view."""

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
class ComplianceEvaluationResult:
    """Partitioned compliance output separating passing candidates and intercept tickets."""

    edition_id: str
    config_hash: str
    evaluated_at_utc: str
    passed_candidates: tuple[EvaluatedCandidate, ...] = field(default_factory=tuple)
    blocked_tickets: tuple[ComplianceInterceptTicket, ...] = field(default_factory=tuple)
    warned_tickets: tuple[ComplianceInterceptTicket, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)
    cache_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "evaluated_at_utc": self.evaluated_at_utc,
            "passed_candidates": [c.to_dict() for c in self.passed_candidates],
            "blocked_tickets": [t.to_dict() for t in self.blocked_tickets],
            "warned_tickets": [t.to_dict() for t in self.warned_tickets],
            "warnings": list(self.warnings),
            "cache_hit": self.cache_hit,
        }
