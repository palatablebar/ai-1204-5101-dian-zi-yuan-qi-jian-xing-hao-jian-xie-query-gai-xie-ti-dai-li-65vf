"""Service facade for versioned BOM lexicon release control and canary routing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from ..core.wal_registry import WalRegistry
from .contracts import (
    CanaryRoutingState,
    EditionDiff,
    EditionPayload,
    EditionSnapshot,
    ReleaseCommitRequest,
)
from .release_engine import LexiconReleaseEngine


class LexiconReleaseService:
    """High-level coordinator for bootstrapping, publishing, routing, and rolling back lexicon editions."""

    def __init__(self, registry: WalRegistry, default_canary_salt: str = "bom-lexicon-canary-v1") -> None:
        self._registry = registry
        self._engine = LexiconReleaseEngine(registry, default_canary_salt=default_canary_salt)

    @property
    def routing_epoch(self) -> int:
        return self._engine.routing_epoch

    def add_routing_change_listener(self, listener: Callable[[CanaryRoutingState], None]) -> None:
        """Subscribe downstream pools to canary/promote/rollback pointer switches (TRAP-61)."""
        self._engine.add_routing_change_listener(listener)

    def bootstrap_from_seed_file(self, seed_path: str | Path) -> EditionSnapshot:
        """Load initial edition from JSON seed if the WAL registry has no editions yet."""
        if self._engine.current_head_version() > 0:
            return self._engine.resolve_edition()
        data = json.loads(Path(seed_path).read_text(encoding="utf-8"))
        return self.publish_from_dict(
            data=data,
            expected_version=0,
            activate_immediately=True,
            canary_percent=0,
        )

    def publish_from_dict(
        self,
        data: dict[str, Any],
        expected_version: int,
        activate_immediately: bool = True,
        canary_percent: int = 0,
    ) -> EditionSnapshot:
        """Publish a new edition parsed from a JSON dictionary under optimistic locking."""
        payload = EditionPayload.from_dict(data)
        req = ReleaseCommitRequest(
            edition_id=str(data["edition_id"]),
            description=str(data.get("description", "")),
            payload=payload,
            expected_version=expected_version,
            activate_immediately=activate_immediately,
            canary_percent=canary_percent,
        )
        return self._engine.commit_edition(req)

    def commit(self, request: ReleaseCommitRequest) -> EditionSnapshot:
        return self._engine.commit_edition(request)

    def set_canary(
        self,
        canary_version: int | None,
        canary_percent: int,
        expected_active_version: int,
        salt: str | None = None,
    ) -> CanaryRoutingState:
        return self._engine.configure_canary(
            canary_version=canary_version,
            canary_percent=canary_percent,
            expected_active_version=expected_active_version,
            salt=salt,
        )

    def rollback_or_promote(self, target_version: int, expected_active_version: int) -> CanaryRoutingState:
        return self._engine.promote_or_rollback(target_version, expected_active_version)

    def resolve_edition(self, routing_key: str = "") -> EditionSnapshot:
        return self._engine.resolve_edition(routing_key=routing_key)

    def get_edition(self, identifier: str | int) -> EditionSnapshot:
        return self._engine.get_by_id_or_version(identifier)

    def get_routing_state(self) -> CanaryRoutingState:
        return self._engine.get_routing_state()

    def list_editions(self, limit: int = 50) -> list[EditionSnapshot]:
        return self._engine.list_editions(limit=limit)

    def diff_editions(self, left_id: str | int, right_id: str | int) -> EditionDiff:
        return self._engine.diff_editions(left_id, right_id)

    def head_version(self) -> int:
        return self._engine.current_head_version()
