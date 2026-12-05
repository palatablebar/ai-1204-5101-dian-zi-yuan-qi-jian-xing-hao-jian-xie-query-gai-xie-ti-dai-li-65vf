"""Pure stdlib ThreadingHTTPServer exposing health, routing, and per-module BOM rewrite APIs."""

from __future__ import annotations

import argparse
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import BomRewritePipeline, DEFAULT_POLICY_PATH, DEFAULT_SEED_PATH, build_pipeline
from .lexicon_release_ctrl import EditionNotFoundError, VersionConflictError
from .rewrite_audit_log import AuditQueryFilter

SUPPORTED_ROUTES: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "module": "system"},
    {"method": "GET", "path": "/routes", "module": "system"},
    {"method": "POST", "path": "/api/v1/tokenize", "module": "part_tokenizer"},
    {"method": "POST", "path": "/api/v1/normalize", "module": "package_normalizer"},
    {"method": "POST", "path": "/api/v1/expand", "module": "bom_synonym_graph"},
    {"method": "POST", "path": "/api/v1/compliance/check", "module": "eol_compliance_gate"},
    {"method": "POST", "path": "/api/v1/rank", "module": "temp_grade_ranker"},
    {"method": "POST", "path": "/api/v1/rewrite", "module": "pipeline"},
    {"method": "GET", "path": "/api/v1/editions", "module": "lexicon_release_ctrl"},
    {"method": "POST", "path": "/api/v1/editions/release", "module": "lexicon_release_ctrl"},
    {"method": "POST", "path": "/api/v1/editions/canary", "module": "lexicon_release_ctrl"},
    {"method": "POST", "path": "/api/v1/editions/canary/withdraw", "module": "lexicon_release_ctrl"},
    {"method": "GET", "path": "/api/v1/edition-pools", "module": "lexicon_release_ctrl"},
    {"method": "GET", "path": "/api/v1/audit/records", "module": "rewrite_audit_log"},
    {"method": "POST", "path": "/api/v1/audit/replay", "module": "rewrite_audit_log"},
)


class BomHttpServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying an injected BomRewritePipeline instance."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], pipeline: BomRewritePipeline) -> None:
        self.pipeline = pipeline
        super().__init__(server_address, BomRequestHandler)


class BomRequestHandler(BaseHTTPRequestHandler):
    """JSON HTTP handler routing requests to M1..M7 services."""

    server: BomHttpServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: Any) -> None:
        body = (json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ValueError("Request body exceeds 2MB limit")
        raw = self.rfile.read(length)
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON body must be an object")
        return parsed

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        pipe = self.server.pipeline

        try:
            if path == "/healthz":
                active = pipe.releases.resolve_edition()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "journal_mode": pipe.registry.journal_mode(),
                        "active_edition": active.edition_id,
                        "active_version": active.edition_version,
                        "config_hash": active.config_hash,
                        "routing_epoch": pipe.releases.routing_epoch,
                    },
                )
                return

            if path == "/routes":
                self._send_json(HTTPStatus.OK, {"routes": list(SUPPORTED_ROUTES)})
                return

            if path == "/api/v1/editions":
                routing = pipe.releases.get_routing_state()
                editions = [ed.to_summary_dict() for ed in pipe.releases.list_editions(limit=50)]
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "routing": routing.to_dict(),
                        "routing_epoch": pipe.releases.routing_epoch,
                        "editions": editions,
                    },
                )
                return

            if path == "/api/v1/edition-pools":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "routing_epoch": pipe.releases.routing_epoch,
                        "graph_pool": pipe.graph.cache_telemetry().to_dict(),
                        "compliance_pool": pipe.compliance.cache_telemetry().to_dict(),
                    },
                )
                return

            if path == "/api/v1/audit/records":
                edition_id = qs.get("edition_id", [None])[0]
                request_id = qs.get("request_id", [None])[0]
                decision = qs.get("decision", [None])[0]
                limit = int(qs.get("limit", ["50"])[0])
                records = pipe.audit.query(
                    AuditQueryFilter(
                        edition_id=edition_id,
                        request_id=request_id,
                        decision=decision,
                        limit=limit,
                    )
                )
                self._send_json(
                    HTTPStatus.OK,
                    {"count": len(records), "records": [r.to_dict() for r in records]},
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found", "path": path})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal_error", "detail": str(exc)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        pipe = self.server.pipeline

        try:
            body = self._read_json_body()
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json", "detail": str(exc)})
            return

        try:
            if path == "/api/v1/tokenize":
                query = str(body.get("query", ""))
                res = pipe.tokenizer.tokenize(query)
                inv = pipe.tokenizer.verify_offset_invariants(res)
                self._send_json(HTTPStatus.OK, {"tokenization": res.to_dict(), "offset_invariants": inv})
                return

            if path == "/api/v1/normalize":
                query = str(body.get("query", ""))
                tok = pipe.tokenizer.tokenize(query)
                norm = pipe.normalizer.normalize(tok)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "normalized": norm.to_dict(),
                        "equivalence_signature": pipe.normalizer.equivalence_signature(norm),
                    },
                )
                return

            if path == "/api/v1/expand":
                query = str(body.get("query", ""))
                routing_key = str(body.get("routing_key", ""))
                edition = pipe.releases.resolve_edition(routing_key=routing_key)
                norm = pipe.normalizer.normalize(pipe.tokenizer.tokenize(query))
                tree = pipe.graph.expand(norm, edition)
                self._send_json(
                    HTTPStatus.OK,
                    {"rewrite_tree": tree.to_dict(), "cache": pipe.graph.cache_telemetry().to_dict()},
                )
                return

            if path == "/api/v1/compliance/check":
                query = str(body.get("query", ""))
                eval_time = body.get("eval_time_utc")
                routing_key = str(body.get("routing_key", ""))
                edition = pipe.releases.resolve_edition(routing_key=routing_key)
                norm = pipe.normalizer.normalize(pipe.tokenizer.tokenize(query))
                tree = pipe.graph.expand(norm, edition)
                comp = pipe.compliance.evaluate_tree(tree, edition, eval_time_utc=eval_time)
                self._send_json(
                    HTTPStatus.OK,
                    {"compliance": comp.to_dict(), "cache": pipe.compliance.cache_telemetry().to_dict()},
                )
                return

            if path == "/api/v1/rank":
                query = str(body.get("query", ""))
                eval_time = body.get("eval_time_utc")
                routing_key = str(body.get("routing_key", ""))
                edition = pipe.releases.resolve_edition(routing_key=routing_key)
                norm = pipe.normalizer.normalize(pipe.tokenizer.tokenize(query))
                tree = pipe.graph.expand(norm, edition)
                comp = pipe.compliance.evaluate_tree(tree, edition, eval_time_utc=eval_time)
                ranking = pipe.ranker.rank(comp, norm, edition=edition)
                self._send_json(HTTPStatus.OK, {"ranking": ranking.to_dict()})
                return

            if path == "/api/v1/rewrite":
                query = str(body.get("query", ""))
                resp = pipe.rewrite(
                    raw_query=query,
                    eval_time_utc=body.get("eval_time_utc"),
                    routing_key=str(body.get("routing_key", "")),
                    request_id=body.get("request_id"),
                    pinned_edition=body.get("pinned_edition"),
                )
                self._send_json(HTTPStatus.OK, resp.to_dict())
                return

            if path == "/api/v1/editions/release":
                expected_version = int(body["expected_version"])
                activate = bool(body.get("activate_immediately", True))
                canary_pct = int(body.get("canary_percent", 0))
                snap = pipe.releases.publish_from_dict(
                    data=body,
                    expected_version=expected_version,
                    activate_immediately=activate,
                    canary_percent=canary_pct,
                )
                self._send_json(HTTPStatus.CREATED, {"edition": snap.to_summary_dict()})
                return

            if path == "/api/v1/editions/canary":
                state = pipe.releases.set_canary(
                    canary_version=body.get("canary_version"),
                    canary_percent=int(body.get("canary_percent", 0)),
                    expected_active_version=int(body["expected_active_version"]),
                    salt=body.get("canary_salt"),
                )
                self._send_json(HTTPStatus.OK, {"routing": state.to_dict()})
                return

            if path == "/api/v1/editions/canary/withdraw":
                withdrawn = pipe.withdraw_canary_edition()
                if withdrawn is None:
                    self._send_json(
                        HTTPStatus.OK,
                        {"withdrawn": None, "routing": pipe.releases.get_routing_state().to_dict()},
                    )
                else:
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "withdrawn": withdrawn.to_summary_dict(),
                            "routing": pipe.releases.get_routing_state().to_dict(),
                            "graph_pool": pipe.graph.cache_telemetry().to_dict(),
                            "compliance_pool": pipe.compliance.cache_telemetry().to_dict(),
                        },
                    )
                return

            if path == "/api/v1/audit/replay":
                from_ed = str(body["from_edition_id"])
                to_ed = str(body["to_edition_id"])
                limit = int(body.get("limit", 100))
                summary = pipe.replay_edition(from_edition_id=from_ed, to_edition_id=to_ed, limit=limit)
                self._send_json(HTTPStatus.OK, {"replay": summary.to_dict()})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found", "path": path})
        except VersionConflictError as exc:
            self._send_json(HTTPStatus.CONFLICT, {"error": "version_conflict", "detail": str(exc)})
        except EditionNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "edition_not_found", "detail": str(exc)})
        except (KeyError, ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "bad_request", "detail": str(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal_error", "detail": str(exc)})


def create_server(host: str, port: int, pipeline: BomRewritePipeline) -> BomHttpServer:
    """Create a bound BomHttpServer (supports port=0 for ephemeral OS-assigned test ports)."""
    return BomHttpServer((host, port), pipeline)


def run_server(
    host: str,
    port: int,
    db_path: str | Path,
    policy_path: str | Path | None = None,
    seed_path: str | Path | None = None,
) -> None:
    pipeline = build_pipeline(db_path=db_path, policy_path=policy_path, seed_path=seed_path)
    server = create_server(host, port, pipeline)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run electronic BOM query rewrite HTTP server")
    parser.add_argument("--host", default=os.environ.get("BOM_QUERY_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("BOM_QUERY_PORT", "8000")))
    parser.add_argument("--db", default=os.environ.get("BOM_QUERY_DB_PATH", "/tmp/elec_bom_query.db"))
    parser.add_argument("--policy", default=os.environ.get("BOM_QUERY_POLICY_PATH", str(DEFAULT_POLICY_PATH)))
    parser.add_argument("--seed", default=os.environ.get("BOM_QUERY_SEED_PATH", str(DEFAULT_SEED_PATH)))
    args = parser.parse_args()
    run_server(
        host=args.host,
        port=args.port,
        db_path=args.db,
        policy_path=args.policy,
        seed_path=args.seed,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
