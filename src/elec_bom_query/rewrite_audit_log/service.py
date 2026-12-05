"""Service facade for BOM rewrite audit logging, atomic JSON exports, and replay checks."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Sequence

from ..bom_synonym_graph.contracts import RewriteTreeResult
from ..core.wal_registry import WalRegistry
from ..eol_compliance_gate.contracts import ComplianceEvaluationResult
from ..lexicon_release_ctrl.contracts import EditionSnapshot
from ..temp_grade_ranker.contracts import RankingResult
from .audit_store import AuditLedgerStore, build_audit_record, compare_replay_pairs
from .contracts import (
    AuditQueryFilter,
    ExportManifest,
    ReplayVerificationSummary,
    RewriteAuditRecord,
)


class RewriteAuditService:
    """Coordinates WAL audit persistence, atomic JSON export, and cross-edition replay verification."""

    def __init__(self, registry: WalRegistry) -> None:
        self._store = AuditLedgerStore(registry)

    def record_execution(
        self,
        request_id: str,
        raw_query: str,
        edition: EditionSnapshot,
        rewrite_tree: RewriteTreeResult,
        compliance: ComplianceEvaluationResult,
        ranking: RankingResult,
    ) -> RewriteAuditRecord:
        """Persist a single BOM rewrite execution to SQLite WAL."""
        record = build_audit_record(
            request_id=request_id,
            raw_query=raw_query,
            edition=edition,
            rewrite_tree=rewrite_tree,
            compliance=compliance,
            ranking=ranking,
        )
        return self._store.insert_record(record)

    def query(self, flt: AuditQueryFilter | None = None) -> list[RewriteAuditRecord]:
        return self._store.query_records(flt)

    def export_json(
        self,
        target_path: str | Path,
        flt: AuditQueryFilter | None = None,
    ) -> ExportManifest:
        """Query matching records and export them via atomic temp-file + fsync + replace."""
        records = self._store.query_records(flt)
        return self._store.export_records_atomically(target_path, records)

    def verify_replay(
        self,
        baseline_records: Sequence[RewriteAuditRecord],
        replay_fn: Callable[[str, str, str], RewriteAuditRecord],
    ) -> ReplayVerificationSummary:
        """Replay historical queries via replay_fn(request_id, raw_query, eval_time_utc) and compare outputs."""
        replayed: list[RewriteAuditRecord] = []
        for base in baseline_records:
            replayed.append(replay_fn(base.request_id, base.raw_query, base.eval_time_utc))
        return compare_replay_pairs(baseline_records, replayed)

    def compare_record_sets(
        self,
        baseline_records: Sequence[RewriteAuditRecord],
        target_records: Sequence[RewriteAuditRecord],
    ) -> ReplayVerificationSummary:
        """Compare two already-collected lists of audit records directly."""
        return compare_replay_pairs(baseline_records, target_records)
