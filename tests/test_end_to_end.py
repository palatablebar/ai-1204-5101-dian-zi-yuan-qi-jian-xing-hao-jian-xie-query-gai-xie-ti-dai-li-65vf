"""End-to-end integration tests covering CLI, HTTP server (port 0), WAL propagation, and degraded data."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

from elec_bom_query import build_pipeline
from elec_bom_query.cli import main as cli_main
from elec_bom_query.lexicon_release_ctrl import VersionConflictError
from elec_bom_query.server import create_server

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SEED_FILE = PROJECT_ROOT / "sample_data" / "lexicon_seed.json"


class TestEndToEndPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "e2e.db"
        self.pipeline = build_pipeline(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_wal_edition_propagation_invalidates_graph_and_compliance_caches_and_audits(self) -> None:
        """Cross-module state propagation (M6 -> M3/M4 -> M7) covering TRAP-26 and TRAP-54."""
        q = "0805 100nF 50V X7R -40~125℃"
        # Evaluate before June 2026 cutover: GRM21BR71H104KA01L is still allowed
        r1 = self.pipeline.rewrite(q, eval_time_utc="2026-05-15T08:00:00Z", request_id="e2e-v1")
        r1_cached = self.pipeline.rewrite(q, eval_time_utc="2026-05-15T08:00:00Z", request_id="e2e-v1-hit")
        self.assertTrue(r1_cached.rewrite_tree.cache_hit)
        self.assertTrue(r1_cached.compliance.cache_hit)
        self.assertEqual(len(r1.compliance.blocked_tickets), 0)

        # Publish edition v2 that prohibits GRM21BR71H104KA01L immediately from 2026-01-01
        seed_data = json.loads(SEED_FILE.read_text(encoding="utf-8"))
        seed_data["edition_id"] = "lex-2026-q2-hotfix"
        seed_data["description"] = "Immediate EOL enforcement hotfix"
        seed_data["eol_rules"].append(
            {
                "rule_id": "PROHIB-HOTFIX-99",
                "pattern": "GRM21BR71H104KA01L",
                "match_type": "EXACT",
                "status": "PROHIBITED",
                "reason": "Immediate quality recall on Murata lot",
                "effective_from": "2026-01-01T00:00:00Z",
                "effective_until": None,
                "rohs_compliant": True,
                "recommended_replacement": "CL21B104KBCNNNC",
            }
        )
        snap_v2 = self.pipeline.releases.publish_from_dict(seed_data, expected_version=1)
        self.assertEqual(snap_v2.edition_version, 2)

        # Downstream M3 and M4 must detect the new config_hash, flush stale caches, and block GRM21BR71H104KA01L
        r2 = self.pipeline.rewrite(q, eval_time_utc="2026-05-15T08:00:00Z", request_id="e2e-v2")
        self.assertFalse(r2.rewrite_tree.cache_hit)
        self.assertFalse(r2.compliance.cache_hit)
        self.assertEqual(self.pipeline.graph.cache_telemetry().invalidations, 1)
        self.assertEqual(self.pipeline.compliance.cache_telemetry().invalidations, 1)
        blocked_codes = [t.part_code for t in r2.compliance.blocked_tickets]
        self.assertIn("GRM21BR71H104KA01L", blocked_codes)
        self.assertEqual(r2.ranking.top_candidate, "CL21B104KBCNNNC")

        # Cross-edition replay in M7 confirms newly blocked part
        replay = self.pipeline.replay_edition("lex-2026-q1-base", "lex-2026-q2-hotfix")
        self.assertGreaterEqual(replay.total_replayed, 1)
        self.assertIn("GRM21BR71H104KA01L", replay.case_diffs[0].newly_blocked_parts)

    def test_degraded_fullwidth_cjk_and_ood_pipeline_invariants(self) -> None:
        """Anti-naive counterexamples across TRAP-45, TRAP-25, TRAP-44, and TRAP-49."""
        # Fullwidth CJK + ligatures evaluated right at +08:00 cutover
        resp_fw = self.pipeline.rewrite(
            "贴片电容\u200b　０８０５／０．１㎌／５０Ｖ／Ｘ７Ｒ±１０％　－４０℃～１２５℃",
            eval_time_utc="2026-06-01T00:00:00+08:00",
        )
        self.assertTrue(self.pipeline.tokenizer.verify_offset_invariants(resp_fw.tokenization)["valid"])
        self.assertEqual(resp_fw.normalized.canonical_spec_key, "CAP:0805:100nF:50V:X7R")
        self.assertIn("GRM21BR71H104KA01L", [t.part_code for t in resp_fw.compliance.blocked_tickets])
        self.assertEqual(resp_fw.ranking.top_candidate, "CL21B104KBCNNNC")
        self.assertGreaterEqual(resp_fw.rewrite_tree.pruned_by_electrical_guard, 1)

        # OOD non-BOM query rejected cleanly
        resp_ood = self.pipeline.rewrite("请帮我订一份午饭和两杯美式咖啡", eval_time_utc="2026-06-01T00:00:00Z")
        self.assertEqual(resp_ood.ranking.decision.value, "REJECT_OOD")
        self.assertEqual(resp_ood.ranking.top_candidate, "")

    def test_cli_demo_and_degraded_emit_valid_json(self) -> None:
        for cmd in ("demo", "degraded"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main([cmd])
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertEqual(data["mode"], cmd)
            self.assertTrue(data["deterministic_replay_verified"])
            self.assertGreaterEqual(data["processed_count"], 5)

    def test_http_server_ephemeral_port_health_routes_rewrite_and_conflict(self) -> None:
        server = create_server("127.0.0.1", 0, self.pipeline)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            with urllib.request.urlopen(f"{base}/healthz", timeout=3) as resp:
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")
                self.assertEqual(health["journal_mode"], "wal")

            with urllib.request.urlopen(f"{base}/routes", timeout=3) as resp:
                routes = json.loads(resp.read().decode("utf-8"))["routes"]
                paths = {r["path"] for r in routes}
                self.assertIn("/api/v1/rewrite", paths)
                self.assertIn("/api/v1/editions/release", paths)

            req_body = json.dumps(
                {"query": "2012M 0.1uF 50V X7R -40~125℃", "eval_time_utc": "2026-06-15T00:00:00Z"}
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{base}/api/v1/rewrite",
                data=req_body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                rw = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(rw["ranking"]["top_candidate"], "CL21B104KBCNNNC")
                self.assertGreaterEqual(rw["audit"]["blocked_count"], 1)

            # Optimistic lock conflict returns HTTP 409
            bad_rel = json.dumps(
                {
                    "edition_id": "stale-ed",
                    "description": "stale",
                    "expected_version": 99,
                    "synonyms": [],
                    "eol_rules": [],
                }
            ).encode("utf-8")
            rel_req = urllib.request.Request(
                f"{base}/api/v1/editions/release",
                data=bad_rel,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(rel_req, timeout=3)
            self.assertEqual(ctx.exception.code, 409)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_optimistic_lock_conflict_on_cli_release_edition(self) -> None:
        spec_file = Path(self.tmpdir.name) / "new_edition.json"
        seed = json.loads(SEED_FILE.read_text(encoding="utf-8"))
        seed["edition_id"] = "lex-cli-v2"
        spec_file.write_text(json.dumps(seed, ensure_ascii=False), encoding="utf-8")

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc_ok = cli_main(["release-edition", "--spec", str(spec_file), "--expected-version", "1", "--db", str(self.db_path)])
        self.assertEqual(rc_ok, 0)
        summary = json.loads(buf.getvalue())
        self.assertEqual(summary["edition_version"], 2)

        # Re-submitting with stale expected-version 1 returns exit code 2
        rc_conflict = cli_main(["release-edition", "--spec", str(spec_file), "--expected-version", "1", "--db", str(self.db_path)])
        self.assertEqual(rc_conflict, 2)

    def test_probability_and_offset_invariants_across_all_normal_samples(self) -> None:
        samples = json.loads((PROJECT_ROOT / "sample_data" / "bom_queries_normal.json").read_text(encoding="utf-8"))
        for item in samples:
            resp = self.pipeline.rewrite(
                raw_query=item["query"],
                eval_time_utc=item["eval_time_utc"],
                routing_key=item["routing_key"],
            )
            self.assertTrue(self.pipeline.tokenizer.verify_offset_invariants(resp.tokenization)["valid"])
            if resp.ranking.candidates:
                prob_sum = sum(c.calibrated_probability for c in resp.ranking.candidates)
                self.assertAlmostEqual(prob_sum, 1.0, places=6)

    def test_concurrent_version_conflict_preserves_atomic_wal_state(self) -> None:
        seed = json.loads(SEED_FILE.read_text(encoding="utf-8"))
        seed["edition_id"] = "lex-v2-atomic"
        self.pipeline.releases.publish_from_dict(seed, expected_version=1)
        seed["edition_id"] = "lex-v2-race"
        with self.assertRaises(VersionConflictError):
            self.pipeline.releases.publish_from_dict(seed, expected_version=1)
        self.assertEqual(self.pipeline.releases.head_version(), 2)


if __name__ == "__main__":
    unittest.main()
