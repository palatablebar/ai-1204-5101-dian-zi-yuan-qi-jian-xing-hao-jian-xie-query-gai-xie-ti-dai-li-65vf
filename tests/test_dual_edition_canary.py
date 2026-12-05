"""Dual-edition canary residency, withdrawal, rollback, and concurrency-safety tests (M8).

Covers:
- TRAP-56: bounded LRU edition pool keeps stable+canary warm (no alternating recompile) and evicts
  beyond the memory ceiling instead of growing unbounded.
- TRAP-57: withdrawing a canary edition recomputes downstream intercept tickets and rankings
  immediately; newly EOL/prohibited parts flip verdict on the very next request.
- TRAP-60: concurrent mixed old/new reads never observe a torn cross-edition synonym graph.
- TRAP-61: rolling back to the stable edition invalidates every canary-derived rewrite/compliance
  result; no canary residue survives in any resident slot or cache.
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from elec_bom_query import build_pipeline
from elec_bom_query.server import create_server
from elec_bom_query.bom_synonym_graph import BomSynonymGraphService, GraphSearchConfig
from elec_bom_query.eol_compliance_gate import ComplianceGateConfig, EolComplianceGateService
from elec_bom_query.lexicon_release_ctrl import (
    EditionPayload,
    EditionSnapshot,
    EolRuleSpec,
    ReleaseCommitRequest,
    SynonymEdgeSpec,
)
from elec_bom_query.package_normalizer import PackageNormalizerService
from elec_bom_query.part_tokenizer import PartTokenizerService

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SEED_FILE = PROJECT_ROOT / "sample_data" / "lexicon_seed.json"


def _make_edition(
    edition_id: str,
    version: int,
    config_hash: str,
    synonyms: list[SynonymEdgeSpec] | None = None,
    rules: list[EolRuleSpec] | None = None,
) -> EditionSnapshot:
    return EditionSnapshot(
        edition_version=version,
        edition_id=edition_id,
        description="dual-edition test",
        config_hash=config_hash,
        payload=EditionPayload(synonyms=tuple(synonyms or ()), eol_rules=tuple(rules or ())),
        created_at_utc="2026-06-01T00:00:00Z",
    )


class TestEditionPoolResidency(unittest.TestCase):
    def setUp(self) -> None:
        self.tok = PartTokenizerService()
        self.norm = PackageNormalizerService()

    def test_trap56_two_editions_stay_resident_without_recompiling_on_alternation(self) -> None:
        """Alternating stable/canary queries compile each graph exactly once and stay cache-warm."""
        ed_old = _make_edition(
            "ed-stable", 1, "hash-stable",
            [SynonymEdgeSpec("LM358DR", "LM358ADR", 0.90, bidirectional=True)],
        )
        ed_new = _make_edition(
            "ed-canary", 2, "hash-canary",
            [SynonymEdgeSpec("LM358DR", "LM2904DR", 0.94, bidirectional=True)],
        )
        svc = BomSynonymGraphService(GraphSearchConfig(max_resident_editions=2))
        q = self.norm.normalize(self.tok.tokenize("LM358DR"))

        # First touch of each edition compiles exactly once.
        svc.expand(q, ed_old)
        svc.expand(q, ed_new)
        tel = svc.cache_telemetry().pool
        self.assertEqual(tel["compilations"], 2)
        self.assertEqual(set(tel["resident_edition_ids"]), {"ed-stable", "ed-canary"})

        # Alternating old/new traffic must never trigger another full graph compilation.
        for _ in range(6):
            svc.expand(q, ed_old)
            svc.expand(q, ed_new)
        tel = svc.cache_telemetry().pool
        self.assertEqual(tel["compilations"], 2)
        self.assertEqual(tel["evictions"], 0)
        self.assertGreaterEqual(tel["cache_hits"], 12)
        # Each edition still returns its own distinct synonym graph (no torn/leaked edges).
        old_parts = {c.part_code for c in svc.expand(q, ed_old).candidates}
        new_parts = {c.part_code for c in svc.expand(q, ed_new).candidates}
        self.assertIn("LM358ADR", old_parts)
        self.assertNotIn("LM2904DR", old_parts)
        self.assertIn("LM2904DR", new_parts)
        self.assertNotIn("LM358ADR", new_parts)

    def test_trap56_memory_ceiling_evicts_lru_slot_when_third_edition_arrives(self) -> None:
        """A third edition deterministically evicts the LRU slot; residency never exceeds the cap."""
        editions = [
            _make_edition(f"ed-{i}", i + 1, f"hash-{i}", [SynonymEdgeSpec(f"MPN{i}", f"ALT{i}", 0.9)])
            for i in range(3)
        ]
        svc = BomSynonymGraphService(GraphSearchConfig(max_resident_editions=2))
        q = self.norm.normalize(self.tok.tokenize("MPN0"))

        svc.expand(q, editions[0])
        svc.expand(q, editions[1])
        # Touch edition 0 so edition 1 becomes LRU.
        svc.expand(q, editions[0])
        svc.expand(q, editions[2])

        tel = svc.cache_telemetry().pool
        self.assertLessEqual(len(tel["resident_edition_ids"]), 2)
        self.assertEqual(tel["evictions"], 1)
        self.assertNotIn("ed-1", tel["resident_edition_ids"])
        self.assertIn("ed-0", tel["resident_edition_ids"])
        self.assertIn("ed-2", tel["resident_edition_ids"])

        # Re-touching the evicted edition recompiles it but the pool stays bounded.
        svc.expand(q, editions[1])
        tel = svc.cache_telemetry().pool
        self.assertEqual(len(tel["resident_edition_ids"]), 2)
        self.assertEqual(tel["compilations"], 4)

    def test_trap56_compliance_pool_also_holds_two_rule_tables(self) -> None:
        ed_a = _make_edition("ed-a", 1, "h-a", rules=[
            EolRuleSpec("R1", "AO3400A", "EXACT", "EOL", "eol", "2026-01-01T00:00:00Z")])
        ed_b = _make_edition("ed-b", 2, "h-b", rules=[])
        from elec_bom_query.bom_synonym_graph import RewriteCandidate

        gate = EolComplianceGateService(ComplianceGateConfig(max_resident_editions=2))
        cands = (RewriteCandidate(part_code="AO3400A", cumulative_weight=0.9, best_depth=1, relation="ALT"),)
        gate.evaluate_candidates(cands, ed_a, "2026-06-01T00:00:00Z")
        gate.evaluate_candidates(cands, ed_b, "2026-06-01T00:00:00Z")
        for _ in range(4):
            gate.evaluate_candidates(cands, ed_a, "2026-06-01T00:00:00Z")
            gate.evaluate_candidates(cands, ed_b, "2026-06-01T00:00:00Z")
        tel = gate.cache_telemetry().pool
        self.assertEqual(tel["compilations"], 2)
        self.assertEqual(set(tel["resident_edition_ids"]), {"ed-a", "ed-b"})


class TestCanaryWithdrawalAndRollback(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "canary.db"
        self.pipeline = build_pipeline(db_path=self.db_path)
        self.query = "0805 100nF 50V X7R -40~125℃"
        self.eval_time = "2026-06-15T00:00:00Z"

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _publish_canary_with_prohibition(self) -> None:
        seed = json.loads(SEED_FILE.read_text(encoding="utf-8"))
        seed["edition_id"] = "lex-canary-recall"
        seed["description"] = "Canary withdrawing a prohibited alternative part"
        seed["eol_rules"].append(
            {
                "rule_id": "PROHIB-CANARY-1",
                "pattern": "CL21B104KBCNNNC",
                "match_type": "EXACT",
                "status": "PROHIBITED",
                "reason": "Canary-stage quality withdrawal",
                "effective_from": "2026-01-01T00:00:00Z",
                "effective_until": None,
                "rohs_compliant": True,
                "recommended_replacement": "C0805C104K5RACTU",
            }
        )
        self.pipeline.releases.publish_from_dict(
            seed, expected_version=1, activate_immediately=False, canary_percent=100
        )

    def test_trap57_withdrawn_canary_part_is_recomputed_immediately(self) -> None:
        # Stable edition allows CL21B104KBCNNNC.
        stable = self.pipeline.rewrite(self.query, eval_time_utc=self.eval_time, routing_key="stable-key")
        stable_blocked = {t.part_code for t in stable.compliance.blocked_tickets}
        self.assertNotIn("CL21B104KBCNNNC", stable_blocked)

        self._publish_canary_with_prohibition()
        canary_resp = self.pipeline.rewrite(self.query, eval_time_utc=self.eval_time, routing_key="canary-key")
        self.assertEqual(canary_resp.edition.edition_id, "lex-canary-recall")
        canary_blocked = {t.part_code for t in canary_resp.compliance.blocked_tickets}
        self.assertIn("CL21B104KBCNNNC", canary_blocked)

        # Withdraw the canary: the very next request recomputes under the stable edition and the
        # prohibition disappears immediately, with ranking re-derived rather than served stale.
        withdrawn = self.pipeline.withdraw_canary_edition()
        self.assertIsNotNone(withdrawn)
        self.assertEqual(withdrawn.edition_id, "lex-canary-recall")
        after = self.pipeline.rewrite(self.query, eval_time_utc=self.eval_time, routing_key="any-key")
        self.assertEqual(after.edition.edition_id, stable.edition.edition_id)
        after_blocked = {t.part_code for t in after.compliance.blocked_tickets}
        self.assertNotIn("CL21B104KBCNNNC", after_blocked)
        self.assertIsNone(self.pipeline.releases.get_routing_state().canary_version)

    def test_trap61_rollback_purges_canary_cache_with_no_residue(self) -> None:
        self._publish_canary_with_prohibition()
        canary_resp = self.pipeline.rewrite(self.query, eval_time_utc=self.eval_time, routing_key="canary-key")
        self.assertEqual(canary_resp.edition.edition_id, "lex-canary-recall")
        # Canary slots and caches are resident.
        graph_tel = self.pipeline.graph.cache_telemetry().pool
        self.assertIn("lex-canary-recall", graph_tel["resident_edition_ids"])

        # Roll the active pointer back to the stable edition (version 1).
        state = self.pipeline.releases.rollback_or_promote(target_version=1, expected_active_version=1)
        self.assertIsNone(state.canary_version)
        epoch_after = self.pipeline.releases.routing_epoch
        self.assertGreaterEqual(epoch_after, 2)

        # First post-rollback stable request must be a recomputation (cache_hit False), proving the
        # canary-era derived results were invalidated rather than silently reused.
        recomputed = self.pipeline.rewrite(self.query, eval_time_utc=self.eval_time, routing_key="k")
        self.assertFalse(recomputed.rewrite_tree.cache_hit)
        self.assertFalse(recomputed.compliance.cache_hit)
        self.assertNotIn(
            "CL21B104KBCNNNC",
            {t.part_code for t in recomputed.compliance.blocked_tickets},
        )

        # Explicitly purge the withdrawn canary slots and assert zero canary residue remains.
        canary_snapshot = self.pipeline.releases.get_edition("lex-canary-recall")
        self.assertTrue(self.pipeline.graph.withdraw_edition(canary_snapshot))
        self.assertTrue(self.pipeline.compliance.withdraw_edition(canary_snapshot))
        graph_ids = self.pipeline.graph.cache_telemetry().pool["resident_edition_ids"]
        gate_ids = self.pipeline.compliance.cache_telemetry().pool["resident_edition_ids"]
        self.assertNotIn("lex-canary-recall", graph_ids)
        self.assertNotIn("lex-canary-recall", gate_ids)

    def test_routing_epoch_advances_on_canary_and_rollback_switches(self) -> None:
        before = self.pipeline.releases.routing_epoch
        self.pipeline.releases.commit(
            ReleaseCommitRequest(
                "ed-canary-x", "x",
                EditionPayload(synonyms=(SynonymEdgeSpec("A", "B", 0.8),)),
                expected_version=1, activate_immediately=False, canary_percent=50,
            )
        )
        mid = self.pipeline.releases.routing_epoch
        self.assertEqual(mid, before + 1)
        self.assertEqual(self.pipeline.graph.pool.routing_epoch, mid)
        self.assertEqual(self.pipeline.compliance.pool.routing_epoch, mid)
        self.pipeline.releases.rollback_or_promote(target_version=1, expected_active_version=1)
        self.assertEqual(self.pipeline.releases.routing_epoch, mid + 1)


class TestConcurrentDualEditionReads(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "concurrent.db"
        self.pipeline = build_pipeline(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_trap60_concurrent_mixed_edition_reads_never_tear_graph(self) -> None:
        """Mixed stable/canary concurrent requests each see one self-consistent edition end-to-end."""
        seed = json.loads(SEED_FILE.read_text(encoding="utf-8"))
        seed["edition_id"] = "lex-canary-concurrent"
        # Distinct synonym target so a torn graph would be detectable.
        seed["synonyms"].append(
            {
                "source": "STM32F103C8T6",
                "target": "GD32F103C8T6-CANARY-MARK",
                "weight": 0.99,
                "bidirectional": False,
                "relation": "CANARY_ALT",
                "package": "LQFP-48",
                "temp_grade": "INDUSTRIAL",
                "voltage_v": 3.3,
                "dielectric": "",
            }
        )
        self.pipeline.releases.publish_from_dict(
            seed, expected_version=1, activate_immediately=False, canary_percent=100
        )
        stable_snapshot = self.pipeline.releases.get_edition(1)
        canary_snapshot = self.pipeline.releases.get_edition(2)
        self.assertEqual(stable_snapshot.edition_id, "lex-2026-q1-base")
        self.assertEqual(canary_snapshot.edition_id, "lex-canary-concurrent")

        errors: list[Exception] = []
        observations: dict[str, set[str]] = {"stable": set(), "canary": set()}
        lock = threading.Lock()
        barrier = threading.Barrier(8)

        def worker(use_canary: bool) -> None:
            try:
                barrier.wait()
                # Pin the immutable edition snapshot per request so routing cannot mix generations.
                edition = canary_snapshot if use_canary else stable_snapshot
                for _ in range(40):
                    tok = self.pipeline.tokenizer.tokenize("STM32F103C8T6 LQFP48")
                    norm = self.pipeline.normalizer.normalize(tok)
                    tree = self.pipeline.graph.expand(norm, edition)
                    comp = self.pipeline.compliance.evaluate_tree(
                        tree, edition, eval_time_utc="2026-06-15T00:00:00Z"
                    )
                    parts = {c.part_code for c in tree.candidates}
                    # Internal consistency: graph, compliance, and edition all bind the same hash.
                    self.assertEqual(tree.edition_id, edition.edition_id)
                    self.assertEqual(tree.config_hash, edition.config_hash)
                    self.assertEqual(comp.edition_id, edition.edition_id)
                    self.assertEqual(comp.config_hash, edition.config_hash)
                    label = "canary" if use_canary else "stable"
                    with lock:
                        observations[label].update(parts)
            except Exception as exc:  # pragma: no cover - surfaced as test failure
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i % 2 == 0,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        self.assertEqual(errors, [])
        # Canary readers always observe the canary marker; stable readers never do (no torn graph).
        self.assertIn("GD32F103C8T6-CANARY-MARK", observations["canary"])
        self.assertNotIn("GD32F103C8T6-CANARY-MARK", observations["stable"])
        # Both editions remain resident after the concurrent burst.
        resident = set(self.pipeline.graph.cache_telemetry().pool["resident_edition_ids"])
        self.assertEqual(resident, {stable_snapshot.edition_id, canary_snapshot.edition_id})


class TestDualEditionHttpEndpoints(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "http.db"
        self.pipeline = build_pipeline(db_path=self.db_path)
        self.server = create_server("127.0.0.1", 0, self.pipeline)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmpdir.cleanup()

    def _post(self, path: str, payload: dict) -> dict:
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _get(self, path: str) -> dict:
        with urllib.request.urlopen(f"{self.base}{path}", timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def test_pool_telemetry_and_canary_withdraw_endpoints(self) -> None:
        # Warm the stable edition.
        self._post(
            "/api/v1/rewrite",
            {"query": "0805 100nF 50V X7R", "eval_time_utc": "2026-06-15T00:00:00Z", "routing_key": "stable"},
        )
        pools_before = self._get("/api/v1/edition-pools")
        self.assertEqual(pools_before["graph_pool"]["pool"]["max_resident_editions"], 2)
        self.assertEqual(len(pools_before["graph_pool"]["pool"]["resident_edition_ids"]), 1)

        # Publish and route a canary edition.
        seed = json.loads(SEED_FILE.read_text(encoding="utf-8"))
        seed["edition_id"] = "lex-http-canary"
        release = self._post(
            "/api/v1/editions/release",
            {**seed, "expected_version": 1, "activate_immediately": False, "canary_percent": 100},
        )
        self.assertEqual(release["edition"]["edition_version"], 2)
        self._post(
            "/api/v1/rewrite",
            {"query": "0805 100nF 50V X7R", "eval_time_utc": "2026-06-15T00:00:00Z", "routing_key": "ck"},
        )
        pools_during = self._get("/api/v1/edition-pools")
        resident = set(pools_during["graph_pool"]["pool"]["resident_edition_ids"])
        self.assertEqual(resident, {"lex-2026-q1-base", "lex-http-canary"})

        # Withdraw via HTTP: canary pointer cleared and pool residency drops back to stable.
        withdrawn = self._post("/api/v1/editions/canary/withdraw", {})
        self.assertEqual(withdrawn["withdrawn"]["edition_id"], "lex-http-canary")
        self.assertIsNone(withdrawn["routing"]["canary_version"])
        self.assertNotIn(
            "lex-http-canary",
            withdrawn["graph_pool"]["pool"]["resident_edition_ids"],
        )
        health = self._get("/healthz")
        self.assertIn("routing_epoch", health)


if __name__ == "__main__":
    unittest.main()
