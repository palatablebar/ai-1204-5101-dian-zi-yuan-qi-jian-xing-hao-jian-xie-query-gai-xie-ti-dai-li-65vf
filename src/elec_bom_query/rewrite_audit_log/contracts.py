"""Public contracts for BOM rewrite audit records, exports, and replay verification."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RewriteAuditRecord:
    """Immutable ledger entry capturing one complete BOM query rewrite execution."""

    audit_id: str
    request_id: str
    raw_query: str
    input_hash: str
    edition_id: str
    edition_version: int
    config_hash: str
    eval_time_utc: str
    decision: str
    top_candidate: str
    blocked_count: int
    output_hash: str
    blocked_parts: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    rewrite_tree: dict[str, Any] = field(default_factory=dict)
    ranking: dict[str, Any] = field(default_factory=dict)
    created_at_utc: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "audit_id": self.audit_id,
            "request_id": self.request_id,
            "raw_query": self.raw_query,
            "input_hash": self.input_hash,
            "edition_id": self.edition_id,
            "edition_version": self.edition_version,
            "config_hash": self.config_hash,
            "eval_time_utc": self.eval_time_utc,
            "decision": self.decision,
            "top_candidate": self.top_candidate,
            "blocked_count": self.blocked_count,
            "output_hash": self.output_hash,
            "blocked_parts": list(self.blocked_parts),
            "rewrite_tree": self.rewrite_tree,
            "ranking": self.ranking,
            "created_at_utc": self.created_at_utc,
        }


@dataclass(frozen=True)
class AuditQueryFilter:
    """Filter criteria for querying persisted audit ledger records."""

    edition_id: str | None = None
    request_id: str | None = None
    decision: str | None = None
    min_blocked_count: int | None = None
    limit: int = 100


@dataclass(frozen=True)
class ExportManifest:
    """Verification manifest returned after atomic JSON audit ledger export."""

    export_path: str
    record_count: int
    payload_sha256: str
    edition_ids: tuple[str, ...]
    exported_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "export_path": self.export_path,
            "record_count": self.record_count,
            "payload_sha256": self.payload_sha256,
            "edition_ids": list(self.edition_ids),
            "exported_at_utc": self.exported_at_utc,
        }


@dataclass(frozen=True)
class ReplayCaseDiff:
    """Comparison outcome for a single query replayed between baseline and target editions."""

    request_id: str
    raw_query: str
    baseline_edition_id: str
    target_edition_id: str
    baseline_output_hash: str
    target_output_hash: str
    exact_match: bool
    baseline_decision: str
    target_decision: str
    baseline_top: str
    target_top: str
    newly_blocked_parts: tuple[str, ...]
    unblocked_parts: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "raw_query": self.raw_query,
            "baseline_edition_id": self.baseline_edition_id,
            "target_edition_id": self.target_edition_id,
            "baseline_output_hash": self.baseline_output_hash,
            "target_output_hash": self.target_output_hash,
            "exact_match": self.exact_match,
            "baseline_decision": self.baseline_decision,
            "target_decision": self.target_decision,
            "baseline_top": self.baseline_top,
            "target_top": self.target_top,
            "newly_blocked_parts": list(self.newly_blocked_parts),
            "unblocked_parts": list(self.unblocked_parts),
        }


@dataclass(frozen=True)
class ReplayVerificationSummary:
    """Aggregate report summarizing cross-edition or same-edition deterministic replay."""

    baseline_edition_id: str
    target_edition_id: str
    same_edition_replay: bool
    total_replayed: int
    exact_match_count: int
    top1_changed_count: int
    decision_changed_count: int
    deterministic_verified: bool
    case_diffs: tuple[ReplayCaseDiff, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline_edition_id": self.baseline_edition_id,
            "target_edition_id": self.target_edition_id,
            "same_edition_replay": self.same_edition_replay,
            "total_replayed": self.total_replayed,
            "exact_match_count": self.exact_match_count,
            "top1_changed_count": self.top1_changed_count,
            "decision_changed_count": self.decision_changed_count,
            "deterministic_verified": self.deterministic_verified,
            "case_diffs": [c.to_dict() for c in self.case_diffs],
        }
