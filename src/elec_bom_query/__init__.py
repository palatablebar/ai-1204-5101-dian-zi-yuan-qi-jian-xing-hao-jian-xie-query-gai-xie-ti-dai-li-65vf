"""Electronic component shorthand query rewriting and versioned alternative lexicon engine."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .bom_synonym_graph import BomSynonymGraphService, GraphSearchConfig, RewriteTreeResult
from .core import WalRegistry
from .eol_compliance_gate import (
    ComplianceEvaluationResult,
    ComplianceGateConfig,
    EolComplianceGateService,
)
from .lexicon_release_ctrl import EditionSnapshot, LexiconReleaseService
from .package_normalizer import NormalizedPartQuery, NormalizerPolicy, PackageNormalizerService
from .part_tokenizer import PartTokenizerService, TokenizationResult, TokenizerConfig
from .rewrite_audit_log import (
    AuditQueryFilter,
    ReplayVerificationSummary,
    RewriteAuditRecord,
    RewriteAuditService,
)
from .temp_grade_ranker import RankerConfig, RankingResult, TempGradeRankerService

DEFAULT_POLICY_PATH = Path(__file__).resolve().parents[2] / "configs" / "bom_lexicon_policy.json"
DEFAULT_SEED_PATH = Path(__file__).resolve().parents[2] / "sample_data" / "lexicon_seed.json"


@dataclass(frozen=True)
class RewritePipelineResponse:
    """End-to-end execution result combining all 7 domain modules."""

    request_id: str
    edition: EditionSnapshot
    tokenization: TokenizationResult
    normalized: NormalizedPartQuery
    rewrite_tree: RewriteTreeResult
    compliance: ComplianceEvaluationResult
    ranking: RankingResult
    audit_record: RewriteAuditRecord

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "edition": self.edition.to_summary_dict(),
            "tokenization": self.tokenization.to_dict(),
            "normalized": self.normalized.to_dict(),
            "rewrite_tree": self.rewrite_tree.to_dict(),
            "compliance": self.compliance.to_dict(),
            "ranking": self.ranking.to_dict(),
            "audit": {
                "audit_id": self.audit_record.audit_id,
                "input_hash": self.audit_record.input_hash,
                "output_hash": self.audit_record.output_hash,
                "blocked_count": self.audit_record.blocked_count,
                "created_at_utc": self.audit_record.created_at_utc,
            },
        }


class BomRewritePipeline:
    """Coordinates M1..M7 with WAL edition propagation and cache invalidation."""

    def __init__(
        self,
        registry: WalRegistry,
        policy_data: dict[str, Any] | None = None,
    ) -> None:
        cfg = policy_data or {}
        self.registry = registry
        self.tokenizer = PartTokenizerService(TokenizerConfig.from_dict(cfg.get("tokenizer")))
        self.normalizer = PackageNormalizerService(NormalizerPolicy.from_dict(cfg.get("normalizer")))
        self.graph = BomSynonymGraphService(GraphSearchConfig.from_dict(cfg.get("graph_search")))
        self.compliance = EolComplianceGateService(ComplianceGateConfig.from_dict(cfg.get("compliance_gate")))
        self.ranker = TempGradeRankerService(RankerConfig.from_dict(cfg.get("ranker")))
        rel_cfg = cfg.get("release_ctrl") or {}
        self.releases = LexiconReleaseService(
            registry=registry,
            default_canary_salt=str(rel_cfg.get("default_canary_salt", "bom-lexicon-canary-v1")),
        )
        self.audit = RewriteAuditService(registry=registry)
        # TRAP-61: every canary/rollback pointer switch advances a monotonic routing epoch in both
        # downstream pools, so results left by a withdrawn edition are invalidated and recomputed
        # on the next touch, with no old-edition residue.
        self.releases.add_routing_change_listener(lambda _state: self.graph.on_routing_changed())
        self.releases.add_routing_change_listener(lambda _state: self.compliance.on_routing_changed())

    def withdraw_canary_edition(self) -> EditionSnapshot | None:
        """Withdraw the current canary: release its compiled graph/rule slots and clear routing.

        Returns the withdrawn canary snapshot, or ``None`` when no canary was attached. The stable
        edition remains active and every canary-derived rewrite/compliance result is purged.
        """
        state = self.releases.get_routing_state()
        if state.canary_version is None:
            return None
        canary = self.releases.get_edition(state.canary_version)
        # Clear the canary pointer atomically (stable active version unchanged).
        self.releases.set_canary(
            canary_version=None,
            canary_percent=0,
            expected_active_version=state.active_version,
        )
        # Epoch already advanced via listener; explicitly drop the withdrawn slots as well.
        self.graph.withdraw_edition(canary)
        self.compliance.withdraw_edition(canary)
        return canary

    def rewrite(
        self,
        raw_query: str,
        eval_time_utc: str | None = None,
        routing_key: str = "",
        request_id: str | None = None,
        pinned_edition: str | int | None = None,
        persist_audit: bool = True,
    ) -> RewritePipelineResponse:
        """Execute M1 -> M2 -> M6 -> M3 -> M4 -> M5 -> M7 for a component query."""
        req_id = request_id or f"req-{uuid.uuid4().hex[:10]}"
        edition = (
            self.releases.get_edition(pinned_edition)
            if pinned_edition is not None
            else self.releases.resolve_edition(routing_key=routing_key)
        )
        tok_result = self.tokenizer.tokenize(raw_query)
        norm_query = self.normalizer.normalize(tok_result)
        rewrite_tree = self.graph.expand(norm_query, edition)
        comp_result = self.compliance.evaluate_tree(rewrite_tree, edition, eval_time_utc=eval_time_utc)
        rank_result = self.ranker.rank(comp_result, norm_query, edition=edition)

        if persist_audit:
            audit_rec = self.audit.record_execution(
                request_id=req_id,
                raw_query=raw_query,
                edition=edition,
                rewrite_tree=rewrite_tree,
                compliance=comp_result,
                ranking=rank_result,
            )
        else:
            audit_rec = self._build_transient_audit(
                req_id, raw_query, edition, rewrite_tree, comp_result, rank_result
            )

        return RewritePipelineResponse(
            request_id=req_id,
            edition=edition,
            tokenization=tok_result,
            normalized=norm_query,
            rewrite_tree=rewrite_tree,
            compliance=comp_result,
            ranking=rank_result,
            audit_record=audit_rec,
        )

    def _build_transient_audit(
        self,
        req_id: str,
        raw_query: str,
        edition: EditionSnapshot,
        rewrite_tree: RewriteTreeResult,
        comp_result: ComplianceEvaluationResult,
        rank_result: RankingResult,
    ) -> RewriteAuditRecord:
        from .core import canonical_sha256

        out_payload = {
            "edition_id": edition.edition_id,
            "config_hash": edition.config_hash,
            "candidates": [c.to_dict() for c in rewrite_tree.candidates],
            "blocked_tickets": [t.to_dict() for t in comp_result.blocked_tickets],
            "warned_tickets": [t.to_dict() for t in comp_result.warned_tickets],
            "ranking": rank_result.to_dict(),
        }
        return RewriteAuditRecord(
            audit_id=f"TMP-{uuid.uuid4().hex[:10].upper()}",
            request_id=req_id,
            raw_query=raw_query,
            input_hash=canonical_sha256({"raw_query": raw_query, "eval_time_utc": comp_result.evaluated_at_utc}),
            edition_id=edition.edition_id,
            edition_version=edition.edition_version,
            config_hash=edition.config_hash,
            eval_time_utc=comp_result.evaluated_at_utc,
            decision=rank_result.decision.value,
            top_candidate=rank_result.top_candidate,
            blocked_count=len(comp_result.blocked_tickets),
            output_hash=canonical_sha256(out_payload),
            blocked_parts=tuple(t.to_dict() for t in comp_result.blocked_tickets),
            rewrite_tree=rewrite_tree.to_dict(),
            ranking=rank_result.to_dict(),
            created_at_utc=comp_result.evaluated_at_utc,
        )

    def replay_edition(
        self,
        from_edition_id: str,
        to_edition_id: str,
        limit: int = 100,
    ) -> ReplayVerificationSummary:
        """Replay stored baseline audit queries against a target lexicon edition."""
        baseline = self.audit.query(AuditQueryFilter(edition_id=from_edition_id, limit=limit))
        baseline.reverse()

        def _replay_one(req_id: str, query_text: str, eval_ts: str) -> RewriteAuditRecord:
            resp = self.rewrite(
                raw_query=query_text,
                eval_time_utc=eval_ts,
                request_id=req_id,
                pinned_edition=to_edition_id,
                persist_audit=False,
            )
            return resp.audit_record

        return self.audit.verify_replay(baseline, _replay_one)


def build_pipeline(
    db_path: str | Path,
    policy_path: str | Path | None = None,
    seed_path: str | Path | None = None,
) -> BomRewritePipeline:
    """Construct a ready-to-serve BomRewritePipeline backed by SQLite WAL."""
    pol_file = Path(policy_path) if policy_path else DEFAULT_POLICY_PATH
    policy_data = json.loads(pol_file.read_text(encoding="utf-8")) if pol_file.is_file() else {}
    registry = WalRegistry(db_path)
    pipeline = BomRewritePipeline(registry=registry, policy_data=policy_data)
    seed_file = Path(seed_path) if seed_path else DEFAULT_SEED_PATH
    if seed_file.is_file():
        pipeline.releases.bootstrap_from_seed_file(seed_file)
    return pipeline


__all__ = [
    "BomRewritePipeline",
    "RewritePipelineResponse",
    "build_pipeline",
]
