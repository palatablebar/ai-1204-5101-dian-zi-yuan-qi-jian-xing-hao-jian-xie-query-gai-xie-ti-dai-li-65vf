"""Command-line interface for electronic component query rewriting and lexicon release control."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

from . import DEFAULT_POLICY_PATH, DEFAULT_SEED_PATH, build_pipeline
from .lexicon_release_ctrl import VersionConflictError
from .server import run_server

SAMPLE_DIR = Path(__file__).resolve().parents[2] / "sample_data"


def _emit_json(payload: Any) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _run_batch_file(sample_file: Path, mode_name: str, policy_path: Path, seed_path: Path) -> dict[str, Any]:
    queries = json.loads(sample_file.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="elec_bom_cli_") as tmpdir:
        db_file = Path(tmpdir) / f"{mode_name}.db"
        pipeline = build_pipeline(db_path=db_file, policy_path=policy_path, seed_path=seed_path)
        active_before = pipeline.releases.resolve_edition()

        results: list[dict[str, Any]] = []
        for item in queries:
            resp = pipeline.rewrite(
                raw_query=item["query"],
                eval_time_utc=item.get("eval_time_utc"),
                routing_key=item.get("routing_key", ""),
                request_id=item.get("request_id"),
            )
            offset_check = pipeline.tokenizer.verify_offset_invariants(resp.tokenization)
            results.append(
                {
                    "request_id": resp.request_id,
                    "raw_query": item["query"],
                    "edition_id": resp.edition.edition_id,
                    "canonical_spec_key": resp.normalized.canonical_spec_key,
                    "offset_invariants_valid": offset_check["valid"],
                    "decision": resp.ranking.decision.value,
                    "top_candidate": resp.ranking.top_candidate,
                    "top_probability": round(resp.ranking.top_probability, 4),
                    "blocked_count": len(resp.compliance.blocked_tickets),
                    "blocked_parts": [t.part_code for t in resp.compliance.blocked_tickets],
                    "warned_parts": [t.part_code for t in resp.compliance.warned_tickets],
                    "ood_reasons": list(resp.ranking.ood_assessment.reasons),
                    "cycle_breaks": resp.rewrite_tree.cycle_breaks,
                }
            )

        # Verify deterministic same-edition replay over logged records
        replay = pipeline.replay_edition(
            from_edition_id=active_before.edition_id,
            to_edition_id=active_before.edition_id,
            limit=len(queries),
        )
        return {
            "mode": mode_name,
            "edition_id": active_before.edition_id,
            "config_hash": active_before.config_hash,
            "journal_mode": pipeline.registry.journal_mode(),
            "processed_count": len(results),
            "deterministic_replay_verified": replay.deterministic_verified,
            "graph_cache": pipeline.graph.cache_telemetry().to_dict(),
            "compliance_cache": pipeline.compliance.cache_telemetry().to_dict(),
            "results": results,
        }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="elec-bom-query",
        description="Electronic component shorthand query rewriting and lexicon release engine",
    )
    parser.add_argument("--policy", default=str(DEFAULT_POLICY_PATH), help="Path to policy JSON file")
    parser.add_argument("--seed", default=str(DEFAULT_SEED_PATH), help="Path to initial lexicon seed JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run normal BOM shorthand queries and verify deterministic replay")
    sub.add_parser("degraded", help="Run dirty/fullwidth/EOL/cyclic/OOD degraded BOM queries")

    p_rewrite = sub.add_parser("rewrite", help="Rewrite a single electronic component query")
    p_rewrite.add_argument("--query", required=True, help="Raw shorthand BOM query string")
    p_rewrite.add_argument("--eval-time", default=None, help="ISO-8601 UTC evaluation timestamp")
    p_rewrite.add_argument("--routing-key", default="cli-user", help="Routing key for canary split")
    p_rewrite.add_argument("--db", default=None, help="SQLite WAL database path (uses temp db if omitted)")

    p_rel = sub.add_parser("release-edition", help="Commit a new lexicon edition under optimistic lock")
    p_rel.add_argument("--spec", required=True, help="JSON file describing the new edition payload")
    p_rel.add_argument("--expected-version", type=int, required=True, help="Expected current WAL head version")
    p_rel.add_argument("--canary-percent", type=int, default=0, help="Canary traffic percentage (0..100)")
    p_rel.add_argument("--no-activate", action="store_true", help="Do not immediately promote edition to active")
    p_rel.add_argument("--db", required=True, help="SQLite WAL database path")

    p_rep = sub.add_parser("replay", help="Replay audit records against a target lexicon edition")
    p_rep.add_argument("--from-edition", required=True, help="Baseline edition_id in audit ledger")
    p_rep.add_argument("--to-edition", required=True, help="Target edition_id to replay against")
    p_rep.add_argument("--db", required=True, help="SQLite WAL database path")
    p_rep.add_argument("--export", default=None, help="Optional path for atomic JSON export")

    p_srv = sub.add_parser("serve", help="Start stdlib HTTP diagnostic & rewrite API server")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8000)
    p_srv.add_argument("--db", required=True, help="SQLite WAL database path")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    policy_path = Path(args.policy)
    seed_path = Path(args.seed)

    if args.command == "demo":
        payload = _run_batch_file(SAMPLE_DIR / "bom_queries_normal.json", "demo", policy_path, seed_path)
        return _emit_json(payload)

    if args.command == "degraded":
        payload = _run_batch_file(SAMPLE_DIR / "bom_queries_degraded.json", "degraded", policy_path, seed_path)
        return _emit_json(payload)

    if args.command == "rewrite":
        if args.db:
            pipeline = build_pipeline(args.db, policy_path=policy_path, seed_path=seed_path)
            resp = pipeline.rewrite(
                raw_query=args.query,
                eval_time_utc=args.eval_time,
                routing_key=args.routing_key,
            )
            return _emit_json(resp.to_dict())
        with tempfile.TemporaryDirectory(prefix="elec_bom_rw_") as tmpdir:
            pipeline = build_pipeline(Path(tmpdir) / "rewrite.db", policy_path=policy_path, seed_path=seed_path)
            resp = pipeline.rewrite(
                raw_query=args.query,
                eval_time_utc=args.eval_time,
                routing_key=args.routing_key,
            )
            return _emit_json(resp.to_dict())

    if args.command == "release-edition":
        pipeline = build_pipeline(args.db, policy_path=policy_path, seed_path=seed_path)
        spec_data = json.loads(Path(args.spec).read_text(encoding="utf-8"))
        try:
            snap = pipeline.releases.publish_from_dict(
                data=spec_data,
                expected_version=args.expected_version,
                activate_immediately=not args.no_activate,
                canary_percent=args.canary_percent,
            )
        except VersionConflictError as exc:
            print(json.dumps({"error": "version_conflict", "detail": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2
        return _emit_json(snap.to_summary_dict())

    if args.command == "replay":
        pipeline = build_pipeline(args.db, policy_path=policy_path, seed_path=seed_path)
        summary = pipeline.replay_edition(from_edition_id=args.from_edition, to_edition_id=args.to_edition)
        output: dict[str, Any] = {"replay": summary.to_dict()}
        if args.export:
            manifest = pipeline.audit.export_json(args.export)
            output["export_manifest"] = manifest.to_dict()
        return _emit_json(output)

    if args.command == "serve":
        run_server(
            host=args.host,
            port=args.port,
            db_path=args.db,
            policy_path=policy_path,
            seed_path=seed_path,
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
