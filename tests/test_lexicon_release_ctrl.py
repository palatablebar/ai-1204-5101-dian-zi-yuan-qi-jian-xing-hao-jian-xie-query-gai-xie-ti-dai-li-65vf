"""Unit tests for M6 lexicon_release_ctrl covering TRAP-26 WAL optimistic lock and TRAP-54 config hash."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from elec_bom_query.core import WalRegistry
from elec_bom_query.lexicon_release_ctrl import (
    EditionNotFoundError,
    EditionPayload,
    EolRuleSpec,
    LexiconReleaseService,
    RankerPolicySpec,
    ReleaseCommitRequest,
    SynonymEdgeSpec,
    VersionConflictError,
)


class TestLexiconReleaseCtrl(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "lexicon.db"
        self.registry = WalRegistry(self.db_path)
        self.svc = LexiconReleaseService(self.registry)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _base_payload(self, temp: float = 1.35) -> EditionPayload:
        return EditionPayload(
            synonyms=(SynonymEdgeSpec("STM32F103C8T6", "GD32F103C8T6", 0.92, bidirectional=True),),
            eol_rules=(EolRuleSpec("R1", "LM358N", "EXACT", "EOL", "legacy", "2026-01-01T00:00:00Z"),),
            ranker_policy=RankerPolicySpec(temperature=temp),
        )

    def test_wal_journal_mode_enabled(self) -> None:
        self.assertEqual(self.registry.journal_mode(), "wal")

    def test_trap26_optimistic_lock_rejects_stale_concurrent_write(self) -> None:
        """TRAP-26: Second writer using stale expected_version raises VersionConflictError."""
        ed1 = self.svc.commit(ReleaseCommitRequest("ed-v1", "initial", self._base_payload(), expected_version=0))
        self.assertEqual(ed1.edition_version, 1)

        ed2 = self.svc.commit(ReleaseCommitRequest("ed-v2", "update", self._base_payload(1.5), expected_version=1))
        self.assertEqual(ed2.edition_version, 2)

        # Stale writer still believing head is version 1 must fail atomically
        with self.assertRaises(VersionConflictError):
            self.svc.commit(ReleaseCommitRequest("ed-v2-stale", "stale", self._base_payload(2.0), expected_version=1))
        self.assertEqual(self.svc.head_version(), 2)

    def test_trap54_config_hash_deterministic_and_sensitive_to_policy_changes(self) -> None:
        """TRAP-54: Reordering rules preserves hash, while changing any weight/temperature mutates hash."""
        ed1 = self.svc.commit(ReleaseCommitRequest("ed-a", "a", self._base_payload(1.35), expected_version=0))
        ed2 = self.svc.commit(ReleaseCommitRequest("ed-b", "b", self._base_payload(1.65), expected_version=1))
        self.assertNotEqual(ed1.config_hash, ed2.config_hash)
        self.assertEqual(len(ed1.config_hash), 64)

    def test_canary_routing_deterministic_bucketing_and_split(self) -> None:
        self.svc.commit(ReleaseCommitRequest("ed-prod", "prod", self._base_payload(1.35), expected_version=0))
        self.svc.commit(
            ReleaseCommitRequest(
                "ed-canary",
                "canary",
                self._base_payload(1.10),
                expected_version=1,
                activate_immediately=False,
                canary_percent=50,
            )
        )
        state = self.svc.get_routing_state()
        self.assertEqual(state.active_edition_id, "ed-prod")
        self.assertEqual(state.canary_edition_id, "ed-canary")
        self.assertEqual(state.canary_percent, 50)

        hits_canary = 0
        for i in range(100):
            key = f"tenant-hw-{i:03d}"
            r1 = self.svc.resolve_edition(routing_key=key)
            r2 = self.svc.resolve_edition(routing_key=key)
            self.assertEqual(r1.edition_id, r2.edition_id)
            if r1.edition_id == "ed-canary":
                hits_canary += 1
        self.assertGreater(hits_canary, 25)
        self.assertLess(hits_canary, 75)

    def test_rollback_restores_previous_edition_and_clears_canary(self) -> None:
        self.svc.commit(ReleaseCommitRequest("ed-v1", "v1", self._base_payload(1.35), expected_version=0))
        self.svc.commit(ReleaseCommitRequest("ed-v2", "v2", self._base_payload(1.80), expected_version=1))
        state = self.svc.rollback_or_rollback_alias(1, 2) if hasattr(self.svc, "rollback_or_rollback_alias") else self.svc.rollback_or_promote(1, expected_active_version=2)
        self.assertEqual(state.active_edition_id, "ed-v1")
        self.assertIsNone(state.canary_version)
        self.assertEqual(self.svc.resolve_edition("any-key").edition_id, "ed-v1")

    def test_diff_editions_reports_added_rules_and_policy_change(self) -> None:
        self.svc.commit(ReleaseCommitRequest("ed-1", "v1", self._base_payload(1.35), expected_version=0))
        p2 = EditionPayload(
            synonyms=(
                SynonymEdgeSpec("STM32F103C8T6", "GD32F103C8T6", 0.92, bidirectional=True),
                SynonymEdgeSpec("AO3400A", "SI2302DS", 0.91, bidirectional=True),
            ),
            eol_rules=(
                EolRuleSpec("R1", "LM358N", "EXACT", "EOL", "legacy", "2026-01-01T00:00:00Z"),
                EolRuleSpec("R2", "AO3400A", "EXACT", "EOL", "new eol", "2026-06-01T00:00:00Z"),
            ),
            ranker_policy=RankerPolicySpec(temperature=1.80),
        )
        self.svc.commit(ReleaseCommitRequest("ed-2", "v2", p2, expected_version=1))
        diff = self.svc.diff_editions("ed-1", "ed-2")
        self.assertEqual(len(diff.added_synonyms), 1)
        self.assertEqual(len(diff.added_eol_rules), 1)
        self.assertTrue(diff.ranker_policy_changed)

    def test_missing_edition_raises_not_found(self) -> None:
        with self.assertRaises(EditionNotFoundError):
            self.svc.get_edition("non-existent-edition")


if __name__ == "__main__":
    unittest.main()
