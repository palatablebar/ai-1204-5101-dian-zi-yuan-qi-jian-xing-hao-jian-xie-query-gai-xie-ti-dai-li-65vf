"""SQLite WAL edition store with optimistic locking, config hashing, and canary bucketing."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Callable

from ..core.wal_registry import WalRegistry, canonical_sha256
from .contracts import (
    CanaryRoutingState,
    EditionDiff,
    EditionNotFoundError,
    EditionPayload,
    EditionSnapshot,
    ReleaseCommitRequest,
    VersionConflictError,
)

RoutingChangeListener = Callable[[CanaryRoutingState], None]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_edition_config_hash(edition_version: int, payload: EditionPayload) -> str:
    """Compute a deterministic SHA-256 digest binding edition version and sorted rules (TRAP-54)."""
    canonical = {
        "edition_version": edition_version,
        "payload": payload.to_canonical_dict(),
    }
    return canonical_sha256(canonical)


def compute_canary_bucket(routing_key: str, salt: str) -> int:
    """Map a routing key deterministically into [0, 99] for canary traffic splitting."""
    digest = hashlib.sha256(f"{routing_key}:{salt}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % 100


class LexiconReleaseEngine:
    """Low-level transactional engine managing WAL lexicon editions and optimistic locks."""

    def __init__(self, registry: WalRegistry, default_canary_salt: str = "bom-lexicon-canary-v1") -> None:
        self._registry = registry
        self._default_salt = default_canary_salt
        # Monotonic in-process routing generation: bumped on every successful pointer mutation so
        # downstream edition pools can purge derived results of withdrawn editions (TRAP-61).
        self._routing_epoch = 0
        self._epoch_lock = threading.RLock()
        self._listeners: tuple[RoutingChangeListener, ...] = ()

    @property
    def routing_epoch(self) -> int:
        with self._epoch_lock:
            return self._routing_epoch

    def add_routing_change_listener(self, listener: RoutingChangeListener) -> None:
        """Register a callback invoked after each successful canary/promote/rollback pointer switch."""
        with self._epoch_lock:
            self._listeners = (*self._listeners, listener)

    def _emit_routing_changed(self, state: CanaryRoutingState) -> None:
        with self._epoch_lock:
            self._routing_epoch += 1
            listeners = self._listeners
        for listener in listeners:
            listener(state)

    def _row_to_snapshot(self, row: sqlite3.Row, routed_via: str = "ACTIVE") -> EditionSnapshot:
        payload_dict = json.loads(row["payload_json"])
        payload = EditionPayload.from_dict(payload_dict)
        return EditionSnapshot(
            edition_version=int(row["edition_version"]),
            edition_id=str(row["edition_id"]),
            description=str(row["description"]),
            config_hash=str(row["config_hash"]),
            payload=payload,
            created_at_utc=str(row["created_at_utc"]),
            routed_via=routed_via,
        )

    def current_head_version(self) -> int:
        with self._registry.read_connection() as conn:
            row = conn.execute("SELECT MAX(edition_version) AS v FROM lexicon_editions;").fetchone()
            return int(row["v"]) if row and row["v"] is not None else 0

    def commit_edition(self, request: ReleaseCommitRequest) -> EditionSnapshot:
        """Commit a new lexicon edition atomically with compare-and-swap version check (TRAP-26)."""
        if not request.edition_id.strip():
            raise ValueError("edition_id must be non-empty")
        if not (0 <= request.canary_percent <= 100):
            raise ValueError("canary_percent must be within [0, 100]")

        now = utc_now_iso()
        with self._registry.immediate_transaction() as conn:
            row = conn.execute("SELECT COALESCE(MAX(edition_version), 0) AS max_ver FROM lexicon_editions;").fetchone()
            current_ver = int(row["max_ver"])
            if current_ver != request.expected_version:
                raise VersionConflictError(
                    f"Optimistic lock conflict: expected version {request.expected_version}, "
                    f"but current WAL head is {current_ver}"
                )

            next_ver = current_ver + 1
            config_hash = compute_edition_config_hash(next_ver, request.payload)
            payload_json = json.dumps(
                request.payload.to_canonical_dict(),
                ensure_ascii=False,
                sort_keys=True,
            )

            try:
                conn.execute(
                    """
                    INSERT INTO lexicon_editions (
                        edition_version, edition_id, description, config_hash, payload_json, created_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?);
                    """,
                    (next_ver, request.edition_id.strip(), request.description.strip(), config_hash, payload_json, now),
                )
            except sqlite3.IntegrityError as exc:
                raise VersionConflictError(f"Duplicate edition_id {request.edition_id!r}: {exc}") from exc

            ptr = conn.execute("SELECT * FROM lexicon_pointer WHERE pointer_id = 1;").fetchone()
            if ptr is None:
                conn.execute(
                    """
                    INSERT INTO lexicon_pointer (
                        pointer_id, active_version, canary_version, canary_percent, canary_salt, updated_at_utc
                    ) VALUES (1, ?, NULL, 0, ?, ?);
                    """,
                    (next_ver, self._default_salt, now),
                )
            elif request.activate_immediately:
                conn.execute(
                    """
                    UPDATE lexicon_pointer
                    SET active_version = ?, canary_version = NULL, canary_percent = 0, updated_at_utc = ?
                    WHERE pointer_id = 1;
                    """,
                    (next_ver, now),
                )
            elif request.canary_percent > 0:
                conn.execute(
                    """
                    UPDATE lexicon_pointer
                    SET canary_version = ?, canary_percent = ?, updated_at_utc = ?
                    WHERE pointer_id = 1;
                    """,
                    (next_ver, request.canary_percent, now),
                )

            saved = conn.execute(
                "SELECT * FROM lexicon_editions WHERE edition_version = ?;",
                (next_ver,),
            ).fetchone()
            snapshot = self._row_to_snapshot(saved, routed_via="ACTIVE" if request.activate_immediately else "CANARY")
        # Pointer mutated (active promotion or canary attach): bump epoch and notify downstream pools.
        if request.activate_immediately or request.canary_percent > 0:
            self._emit_routing_changed(self.get_routing_state())
        return snapshot

    def configure_canary(
        self,
        canary_version: int | None,
        canary_percent: int,
        expected_active_version: int,
        salt: str | None = None,
    ) -> CanaryRoutingState:
        """Update canary split atomically while verifying the active version has not shifted."""
        if not (0 <= canary_percent <= 100):
            raise ValueError("canary_percent must be within [0, 100]")
        now = utc_now_iso()
        with self._registry.immediate_transaction() as conn:
            ptr = conn.execute("SELECT * FROM lexicon_pointer WHERE pointer_id = 1;").fetchone()
            if ptr is None:
                raise EditionNotFoundError("No editions have been bootstrapped yet")
            if int(ptr["active_version"]) != expected_active_version:
                raise VersionConflictError(
                    f"Active version changed: expected {expected_active_version}, found {ptr['active_version']}"
                )
            if canary_version is not None:
                exists = conn.execute(
                    "SELECT 1 FROM lexicon_editions WHERE edition_version = ?;",
                    (canary_version,),
                ).fetchone()
                if not exists:
                    raise EditionNotFoundError(f"Canary edition version {canary_version} not found")
            effective_salt = salt if salt else str(ptr["canary_salt"])
            conn.execute(
                """
                UPDATE lexicon_pointer
                SET canary_version = ?, canary_percent = ?, canary_salt = ?, updated_at_utc = ?
                WHERE pointer_id = 1 AND active_version = ?;
                """,
                (canary_version, canary_percent if canary_version is not None else 0, effective_salt, now, expected_active_version),
            )
        state = self.get_routing_state()
        self._emit_routing_changed(state)
        return state

    def promote_or_rollback(self, target_version: int, expected_active_version: int) -> CanaryRoutingState:
        """Switch active pointer to target_version atomically (clears canary)."""
        now = utc_now_iso()
        with self._registry.immediate_transaction() as conn:
            ptr = conn.execute("SELECT * FROM lexicon_pointer WHERE pointer_id = 1;").fetchone()
            if ptr is None:
                raise EditionNotFoundError("No active lexicon pointer found")
            if int(ptr["active_version"]) != expected_active_version:
                raise VersionConflictError(
                    f"Active version conflict during switch: expected {expected_active_version}, found {ptr['active_version']}"
                )
            exists = conn.execute(
                "SELECT 1 FROM lexicon_editions WHERE edition_version = ?;",
                (target_version,),
            ).fetchone()
            if not exists:
                raise EditionNotFoundError(f"Target edition version {target_version} does not exist")
            conn.execute(
                """
                UPDATE lexicon_pointer
                SET active_version = ?, canary_version = NULL, canary_percent = 0, updated_at_utc = ?
                WHERE pointer_id = 1 AND active_version = ?;
                """,
                (target_version, now, expected_active_version),
            )
        state = self.get_routing_state()
        # Rollback/promotion: withdrawn canary artifacts must be purged downstream immediately (TRAP-61).
        self._emit_routing_changed(state)
        return state

    def get_routing_state(self) -> CanaryRoutingState:
        with self._registry.read_connection() as conn:
            ptr = conn.execute("SELECT * FROM lexicon_pointer WHERE pointer_id = 1;").fetchone()
            if ptr is None:
                raise EditionNotFoundError("No editions published in WAL store")
            active_row = conn.execute(
                "SELECT edition_id FROM lexicon_editions WHERE edition_version = ?;",
                (int(ptr["active_version"]),),
            ).fetchone()
            canary_ver = int(ptr["canary_version"]) if ptr["canary_version"] is not None else None
            canary_id = None
            if canary_ver is not None:
                c_row = conn.execute(
                    "SELECT edition_id FROM lexicon_editions WHERE edition_version = ?;",
                    (canary_ver,),
                ).fetchone()
                canary_id = str(c_row["edition_id"]) if c_row else None
            return CanaryRoutingState(
                active_version=int(ptr["active_version"]),
                active_edition_id=str(active_row["edition_id"]),
                canary_version=canary_ver,
                canary_edition_id=canary_id,
                canary_percent=int(ptr["canary_percent"]),
                canary_salt=str(ptr["canary_salt"]),
                updated_at_utc=str(ptr["updated_at_utc"]),
            )

    def resolve_edition(self, routing_key: str = "") -> EditionSnapshot:
        """Select active or canary edition deterministically for a given routing key."""
        with self._registry.read_connection() as conn:
            ptr = conn.execute("SELECT * FROM lexicon_pointer WHERE pointer_id = 1;").fetchone()
            if ptr is None:
                raise EditionNotFoundError("No editions published in WAL store")
            chosen_ver = int(ptr["active_version"])
            routed_via = "ACTIVE"
            canary_ver = ptr["canary_version"]
            canary_pct = int(ptr["canary_percent"])
            if canary_ver is not None and canary_pct > 0 and routing_key:
                bucket = compute_canary_bucket(routing_key, str(ptr["canary_salt"]))
                if bucket < canary_pct:
                    chosen_ver = int(canary_ver)
                    routed_via = "CANARY"
            row = conn.execute(
                "SELECT * FROM lexicon_editions WHERE edition_version = ?;",
                (chosen_ver,),
            ).fetchone()
            return self._row_to_snapshot(row, routed_via=routed_via)

    def get_by_id_or_version(self, identifier: str | int) -> EditionSnapshot:
        with self._registry.read_connection() as conn:
            if isinstance(identifier, int):
                row = conn.execute(
                    "SELECT * FROM lexicon_editions WHERE edition_version = ?;",
                    (identifier,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM lexicon_editions WHERE edition_id = ?;",
                    (identifier,),
                ).fetchone()
            if row is None:
                raise EditionNotFoundError(f"Lexicon edition not found: {identifier}")
            return self._row_to_snapshot(row, routed_via="PINNED")

    def list_editions(self, limit: int = 50) -> list[EditionSnapshot]:
        with self._registry.read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM lexicon_editions ORDER BY edition_version DESC LIMIT ?;",
                (max(1, int(limit)),),
            ).fetchall()
            return [self._row_to_snapshot(r, routed_via="HISTORY") for r in rows]

    def diff_editions(self, left_id: str | int, right_id: str | int) -> EditionDiff:
        left = self.get_by_id_or_version(left_id)
        right = self.get_by_id_or_version(right_id)
        left_syns = {f"{s.source}->{s.target}:{s.weight:.4f}" for s in left.payload.synonyms}
        right_syns = {f"{s.source}->{s.target}:{s.weight:.4f}" for s in right.payload.synonyms}
        left_rules = {f"{r.rule_id}:{r.pattern}:{r.status}" for r in left.payload.eol_rules}
        right_rules = {f"{r.rule_id}:{r.pattern}:{r.status}" for r in right.payload.eol_rules}
        return EditionDiff(
            from_edition_id=left.edition_id,
            to_edition_id=right.edition_id,
            from_config_hash=left.config_hash,
            to_config_hash=right.config_hash,
            added_synonyms=tuple(sorted(right_syns - left_syns)),
            removed_synonyms=tuple(sorted(left_syns - right_syns)),
            added_eol_rules=tuple(sorted(right_rules - left_rules)),
            removed_eol_rules=tuple(sorted(left_rules - right_rules)),
            ranker_policy_changed=left.payload.ranker_policy.to_dict() != right.payload.ranker_policy.to_dict(),
        )
