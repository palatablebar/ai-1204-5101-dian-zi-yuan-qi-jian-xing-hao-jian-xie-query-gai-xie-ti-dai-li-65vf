"""Unit tests for M3 bom_synonym_graph covering TRAP-20 cycles, TRAP-49 beam/drift guards, and TRAP-54 cache."""

from __future__ import annotations

import unittest

from elec_bom_query.bom_synonym_graph import BomSynonymGraphService, GraphSearchConfig
from elec_bom_query.lexicon_release_ctrl import EditionPayload, EditionSnapshot, SynonymEdgeSpec
from elec_bom_query.package_normalizer import PackageNormalizerService
from elec_bom_query.part_tokenizer import PartTokenizerService


def _make_edition(edition_id: str, config_hash: str, synonyms: list[SynonymEdgeSpec]) -> EditionSnapshot:
    return EditionSnapshot(
        edition_version=1,
        edition_id=edition_id,
        description="test",
        config_hash=config_hash,
        payload=EditionPayload(synonyms=tuple(synonyms)),
        created_at_utc="2026-06-01T00:00:00Z",
    )


class TestBomSynonymGraph(unittest.TestCase):
    def setUp(self) -> None:
        self.tok = PartTokenizerService()
        self.norm = PackageNormalizerService()

    def test_trap20_tarjan_scc_cycle_detection_and_loop_termination(self) -> None:
        """TRAP-20: Bidirectional 3-cycle STM32 <-> GD32 <-> APM32 terminates without infinite loops."""
        ed = _make_edition(
            "ed-cyc-1",
            "hash-cyc-1",
            [
                SynonymEdgeSpec("STM32F103C8T6", "GD32F103C8T6", 0.93, bidirectional=True, package="LQFP-48"),
                SynonymEdgeSpec("GD32F103C8T6", "APM32F103C8T6", 0.90, bidirectional=True, package="LQFP-48"),
                SynonymEdgeSpec("APM32F103C8T6", "STM32F103C8T6", 0.88, bidirectional=False, package="LQFP-48"),
            ],
        )
        svc = BomSynonymGraphService(GraphSearchConfig(beam_width=6, max_hops=4))
        q = self.norm.normalize(self.tok.tokenize("STM32F103C8T6 LQFP48"))
        res = svc.expand(q, ed)

        self.assertGreaterEqual(len(res.cycle_report.scc_cycles), 1)
        self.assertIn(("APM32F103C8T6", "GD32F103C8T6", "STM32F103C8T6"), res.cycle_report.scc_cycles)
        self.assertGreater(res.cycle_breaks, 0)
        parts = [c.part_code for c in res.candidates]
        self.assertEqual(len(parts), len(set(parts)))
        self.assertIn("GD32F103C8T6", parts)
        self.assertIn("APM32F103C8T6", parts)

    def test_trap49_beam_width_and_max_candidates_prevent_fanout_explosion(self) -> None:
        """TRAP-49: Dense fan-out graph is strictly bounded by beam_width and max_total_candidates."""
        edges = [
            SynonymEdgeSpec("MCU32HUB01", f"ALT_MCU_{i:02d}", 0.95 - i * 0.02, bidirectional=False)
            for i in range(15)
        ]
        for i in range(6):
            for j in range(5):
                edges.append(
                    SynonymEdgeSpec(f"ALT_MCU_{i:02d}", f"LEAF_MCU_{i}_{j}", 0.90 - j * 0.03, bidirectional=False)
                )
        ed = _make_edition("ed-fanout", "hash-fanout", edges)
        svc = BomSynonymGraphService(GraphSearchConfig(beam_width=3, max_hops=2, max_total_candidates=5))
        q = self.norm.normalize(self.tok.tokenize("MCU32HUB01"))
        res = svc.expand(q, ed)

        self.assertLessEqual(len(res.candidates), 5)
        self.assertGreater(res.pruned_by_beam, 0)

    def test_trap49_electrical_guard_blocks_voltage_and_dielectric_downgrade(self) -> None:
        """TRAP-49: 50V X7R request prunes 25V Y5V synonym branch to prevent silent electrical drift."""
        ed = _make_edition(
            "ed-guard",
            "hash-guard",
            [
                SynonymEdgeSpec(
                    "CAP:0805:100nF:50V:X7R", "CL21B104KBCNNNC", 0.95,
                    package="0805", voltage_v=50.0, dielectric="X7R",
                ),
                SynonymEdgeSpec(
                    "CL21B104KBCNNNC", "CL21F104ZACNNNC", 0.80,
                    package="0805", voltage_v=25.0, dielectric="Y5V",
                ),
                SynonymEdgeSpec(
                    "CL21B104KBCNNNC", "C0805C104K5RACTU", 0.92,
                    package="0805", voltage_v=50.0, dielectric="X7R",
                ),
            ],
        )
        svc = BomSynonymGraphService(GraphSearchConfig(enforce_electrical_guard=True))
        q = self.norm.normalize(self.tok.tokenize("0805 100nF 50V X7R"))
        res = svc.expand(q, ed)
        parts = [c.part_code for c in res.candidates]
        self.assertIn("CL21B104KBCNNNC", parts)
        self.assertIn("C0805C104K5RACTU", parts)
        self.assertNotIn("CL21F104ZACNNNC", parts)
        self.assertGreaterEqual(res.pruned_by_electrical_guard, 1)

    def test_trap54_cache_invalidation_on_config_hash_change(self) -> None:
        """TRAP-54: Publishing a new config_hash flushes stale rewrite cache immediately."""
        ed1 = _make_edition(
            "ed-v1", "hash-v1",
            [SynonymEdgeSpec("LM358DR", "LM358ADR", 0.90, bidirectional=True)],
        )
        ed2 = _make_edition(
            "ed-v2", "hash-v2",
            [SynonymEdgeSpec("LM358DR", "LM2904DR", 0.94, bidirectional=True)],
        )
        svc = BomSynonymGraphService()
        q = self.norm.normalize(self.tok.tokenize("LM358DR"))

        r1 = svc.expand(q, ed1)
        r1_cached = svc.expand(q, ed1)
        self.assertFalse(r1.cache_hit)
        self.assertTrue(r1_cached.cache_hit)
        self.assertIn("LM358ADR", [c.part_code for c in r1_cached.candidates])

        r2 = svc.expand(q, ed2)
        self.assertFalse(r2.cache_hit)
        self.assertIn("LM2904DR", [c.part_code for c in r2.candidates])
        self.assertNotIn("LM358ADR", [c.part_code for c in r2.candidates])
        tel = svc.cache_telemetry()
        self.assertEqual(tel.invalidations, 1)
        self.assertEqual(tel.bound_config_hash, "hash-v2")

    def test_self_loop_detected_in_cycle_report(self) -> None:
        ed = _make_edition("ed-self", "hash-self", [SynonymEdgeSpec("AO3400A", "AO3400A", 0.99)])
        svc = BomSynonymGraphService()
        rep = svc.audit_cycles(ed)
        self.assertIn(("AO3400A",), rep.scc_cycles)

    def test_min_cumulative_weight_prunes_weak_long_paths(self) -> None:
        ed = _make_edition(
            "ed-weak",
            "hash-weak",
            [
                SynonymEdgeSpec("P100A", "P200B", 0.50),
                SynonymEdgeSpec("P200B", "P300C", 0.40),
            ],
        )
        svc = BomSynonymGraphService(GraphSearchConfig(min_cumulative_weight=0.35, max_hops=3))
        q = self.norm.normalize(self.tok.tokenize("P100A"))
        res = svc.expand(q, ed)
        parts = [c.part_code for c in res.candidates]
        self.assertIn("P200B", parts)
        self.assertNotIn("P300C", parts)

    def test_empty_seeds_returns_empty_candidates(self) -> None:
        ed = _make_edition("ed-empty", "hash-empty", [])
        svc = BomSynonymGraphService()
        q = self.norm.normalize(self.tok.tokenize("完全无关文本"))
        res = svc.expand(q, ed)
        self.assertEqual(res.candidates, ())


if __name__ == "__main__":
    unittest.main()
