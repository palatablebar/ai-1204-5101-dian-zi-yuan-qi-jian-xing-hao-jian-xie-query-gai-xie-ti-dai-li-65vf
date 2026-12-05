"""SQLite WAL audit ledger persistence, atomic export, and deterministic replay comparison."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from ..bom_synonym_graph.contracts import RewriteTreeResult
from ..core.wal_registry import WalRegistry, atomic_write_json, canonical_sha256
from ..eol_compliance_gate.contracts import ComplianceEvaluationResult
from ..lexicon_release_ctrl.contracts import EditionSnapshot
from ..temp_grade_ranker.contracts import RankingResult
from .contracts import (
    AuditQueryFilter,
    ExportManifest,
    ReplayCaseDiff,
    ReplayVerificationSummary,
    RewriteAuditRecord,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_input_hash(raw_query: str, eval_time_utc: str) -> str:
    """Compute a stable SHA-256 fingerprint over query text and normalized evaluation time."""
    return canonical_sha256({"raw_query": raw_query, "eval_time_utc": eval_time_utc})


def compute_output_hash(
    edition_id: str,
    config_hash: str,
    rewrite_tree: RewriteTreeResult,
    compliance: ComplianceEvaluationResult,
    ranking: RankingResult,
) -> str:
    """Compute a deterministic fingerprint over all rewrite, compliance, and ranking outputs."""
    payload = {
        "edition_id": edition_id,
        "config_hash": config_hash,
        "candidates": [c.to_dict() for c in rewrite_tree.candidates],
        "blocked_tickets": [t.to_dict() for t in compliance.blocked_tickets],
        "warned_tickets": [t.to_dict() for t in compliance.warned_tickets],
        "ranking": ranking.to_dict(),
    }
    return canonical_sha256(payload)


def build_audit_record(
    request_id: str,
    raw_query: str,
    edition: EditionSnapshot,
    rewrite_tree: RewriteTreeResult,
    compliance: ComplianceEvaluationResult,
    ranking: RankingResult,
) -> RewriteAuditRecord:
    """Assemble an immutable RewriteAuditRecord from pipeline stage outputs."""
    eval_iso = compliance.evaluated_at_utc
    input_hash = compute_input_hash(raw_query, eval_iso)
    output_hash = compute_output_hash(
        edition_id=edition.edition_id,
        config_hash=edition.config_hash,
        rewrite_tree=rewrite_tree,
        compliance=compliance,
        ranking=ranking,
    )
    audit_id = f"AUD-{uuid.uuid4().hex[:12].upper()}"
    blocked_dicts = tuple(t.to_dict() for t in compliance.blocked_tickets)

    return RewriteAuditRecord(
        audit_id=audit_id,
        request_id=request_id,
        raw_query=raw_query,
        input_hash=input_hash,
        edition_id=edition.edition_id,
        edition_version=edition.edition_version,
        config_hash=edition.config_hash,
        eval_time_utc=eval_iso,
        decision=ranking.decision.value,
        top_candidate=ranking.top_candidate,
        blocked_count=len(blocked_dicts),
        output_hash=output_hash,
        blocked_parts=blocked_dicts,
        rewrite_tree=rewrite_tree.to_dict(),
        ranking=ranking.to_dict(),
        created_at_utc=_utc_now(),
    )


class AuditLedgerStore:
    """SQLite WAL backing store for rewrite audit records and atomic JSON export."""

    def __init__(self, registry: WalRegistry) -> None:
        self._registry = registry

    def _row_to_record(self, row: sqlite3.Row) -> RewriteAuditRecord:
        return RewriteAuditRecord(
            audit_id=str(row["audit_id"]),
            request_id=str(row["request_id"]),
            raw_query=str(row["raw_query"]),
            input_hash=str(row["input_hash"]),
            edition_id=str(row["edition_id"]),
            edition_version=int(row["edition_version"]),
            config_hash=str(row["config_hash"]),
            eval_time_utc=str(row["eval_time_utc"]),
            decision=str(row["decision"]),
            top_candidate=str(row["top_candidate"]),
            blocked_count=int(row["blocked_count"]),
            output_hash=str(row["output_hash"]),
            blocked_parts=tuple(json.loads(row["blocked_parts_json"])),
            rewrite_tree=json.loads(row["rewrite_tree_json"]),
            ranking=json.loads(row["ranking_json"]),
            created_at_utc=str(row["created_at_utc"]),
        )

    def insert_record(self, record: RewriteAuditRecord) -> RewriteAuditRecord:
        with self._registry.immediate_transaction() as conn:
            conn.execute(
                """
                INSERT INTO rewrite_audit_records (
                    audit_id, request_id, raw_query, input_hash,
                    edition_id, edition_version, config_hash, eval_time_utc,
                    decision, top_candidate, blocked_count, output_hash,
                    blocked_parts_json, rewrite_tree_json, ranking_json, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    record.audit_id,
                    record.request_id,
                    record.raw_query,
                    record.input_hash,
                    record.edition_id,
                    record.edition_version,
                    record.config_hash,
                    record.eval_time_utc,
                    record.decision,
                    record.top_candidate,
                    record.blocked_count,
                    record.output_hash,
                    json.dumps(list(record.blocked_parts), ensure_ascii=False, sort_keys=True),
                    json.dumps(record.rewrite_tree, ensure_ascii=False, sort_keys=True),
                    json.dumps(record.ranking, ensure_ascii=False, sort_keys=True),
                    record.created_at_utc,
                ),
            )
        return record

    def query_records(self, flt: AuditQueryFilter | None = None) -> list[RewriteAuditRecord]:
        criteria = flt or AuditQueryFilter()
        clauses: list[str] = []
        params: list[Any] = []
        if criteria.edition_id:
            clauses.append("edition_id = ?")
            params.append(criteria.edition_id)
        if criteria.request_id:
            clauses.append("request_id = ?")
            params.append(criteria.request_id)
        if criteria.decision:
            clauses.append("decision = ?")
            params.append(criteria.decision)
        if criteria.min_blocked_count is not None:
            clauses.append("blocked_count >= ?")
            params.append(int(criteria.min_blocked_count))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT * FROM rewrite_audit_records
            {where_sql}
            ORDER BY created_at_utc DESC, audit_id DESC
            LIMIT ?;
        """
        params.append(max(1, int(criteria.limit)))
        with self._registry.read_connection() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_record(r) for r in rows]

    def export_records_atomically(
        self,
        target_path: str | Path,
        records: Sequence[RewriteAuditRecord],
    ) -> ExportManifest:
        """Atomically write audit records to disk and return a cryptographic manifest."""
        serialized = [r.to_dict() for r in records]
        exported_at = _utc_now()
        editions = tuple(sorted({r.edition_id for r in records}))
        digest = canonical_sha256(serialized)
        envelope = {
            "exported_at_utc": exported_at,
            "record_count": len(serialized),
            "edition_ids": list(editions),
            "payload_sha256": digest,
            "records": serialized,
        }
        dest = atomic_write_json(target_path, envelope)
        return ExportManifest(
            export_path=str(dest),
            record_count=len(serialized),
            payload_sha256=digest,
            edition_ids=editions,
            exported_at_utc=exported_at,
        )


def compare_replay_pairs(
    baseline_records: Sequence[RewriteAuditRecord],
    target_records: Sequence[RewriteAuditRecord],
) -> ReplayVerificationSummary:
    """Compare baseline and replayed target audit records to quantify edition drift or determinism."""
    if len(baseline_records) != len(target_records):
        raise ValueError("baseline_records and target_records must have identical lengths")
    if not baseline_records:
        return ReplayVerificationSummary(
            baseline_edition_id="",
            target_edition_id="",
            same_edition_replay=True,
            total_replayed=0,
            exact_match_count=0,
            top1_changed_count=0,
            decision_changed_count=0,
            deterministic_verified=True,
            case_diffs=tuple(),
        )

    diffs: list[ReplayCaseDiff] = []
    exact_matches = 0
    top1_changes = 0
    decision_changes = 0

    for base, targ in zip(baseline_records, target_records):
        base_blocked = {str(t.get("part_code", "")) for t in base.blocked_parts}
        targ_blocked = {str(t.get("part_code", "")) for t in targ.blocked_parts}
        exact = base.output_hash == targ.output_hash
        if exact:
            exact_matches += 1
        if base.top_candidate != targ.top_candidate:
            top1_changes += 1
        if base.decision != targ.decision:
            decision_changes += 1

        diffs.append(
            ReplayCaseDiff(
                request_id=base.request_id,
                raw_query=base.raw_query,
                baseline_edition_id=base.edition_id,
                target_edition_id=targ.edition_id,
                baseline_output_hash=base.output_hash,
                target_output_hash=targ.output_hash,
                exact_match=exact,
                baseline_decision=base.decision,
                target_decision=targ.decision,
                baseline_top=base.top_candidate,
                target_top=targ.top_candidate,
                newly_blocked_parts=tuple(sorted(targ_blocked - base_blocked)),
                unblocked_parts=tuple(sorted(base_blocked - targ_blocked)),
            )
        )

    base_ed = baseline_records[0].edition_id
    targ_ed = target_records[0].edition_id
    same_ed = (
        base_ed == targ_ed
        and baseline_records[0].config_hash == target_records[0].config_hash
    )
    deterministic_ok = (exact_matches == len(diffs)) if same_ed else True

    return ReplayVerificationSummary(
        baseline_edition_id=base_ed,
        target_edition_id=targ_ed,
        same_edition_replay=same_ed,
        total_replayed=len(diffs),
        exact_match_count=exact_matches,
        top1_changed_count=top1_changes,
        decision_changed_count=decision_changes,
        deterministic_verified=deterministic_ok,
        case_diffs=tuple(diffs),
    )
