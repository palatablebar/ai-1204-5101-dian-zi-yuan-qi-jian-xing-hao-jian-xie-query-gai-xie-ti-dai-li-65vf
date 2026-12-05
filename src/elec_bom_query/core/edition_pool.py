"""Thread-safe bounded LRU pool of per-edition compiled artifacts (M8 dual-edition residency).

The canary gray-release routes a fraction of traffic to the new edition while the rest stays on
the stable edition. A naive service binds a single compiled graph/table at a time, so alternating
old/new queries force a full recompile (Tarjan SCC + adjacency build / rule-table build) on every
request, and keeping two unmanaged resident copies pushes the process toward the memory ceiling.

``EditionArtifactPool`` keeps at most ``max_resident_editions`` compiled slots (default 2 = stable
+ canary), each carrying its own independent result cache. LRU eviction bounds memory deterministically
while the two live routing editions stay warm, eliminating alternating-query recompilation without
unbounded residency. A monotonically increasing ``routing_epoch`` lets the pipeline invalidate every
derived result left behind by a withdrawn edition the instant routing switches back (TRAP-61).
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable, Generic, TypeVar

from ..lexicon_release_ctrl.contracts import EditionSnapshot

ArtifactT = TypeVar("ArtifactT")


@dataclass(frozen=True)
class EditionSlot(Generic[ArtifactT]):
    """One resident compiled artifact together with its edition-scoped mutable result cache."""

    edition_id: str
    edition_version: int
    config_hash: str
    artifact: ArtifactT
    cache: OrderedDict
    routing_epoch: int


@dataclass(frozen=True)
class EditionPoolTelemetry:
    """Snapshot of pool residency, eviction, and routing-epoch invalidation counters."""

    pool_name: str
    max_resident_editions: int
    resident_edition_ids: tuple[str, ...]
    resident_versions: tuple[int, ...]
    total_cache_entries: int
    compilations: int
    evictions: int
    drift_purges: int
    cache_hits: int
    cache_misses: int
    routing_epoch_invalidations: int
    current_routing_epoch: int

    def to_dict(self) -> dict:
        return {
            "pool_name": self.pool_name,
            "max_resident_editions": self.max_resident_editions,
            "resident_edition_ids": list(self.resident_edition_ids),
            "resident_versions": list(self.resident_versions),
            "total_cache_entries": self.total_cache_entries,
            "compilations": self.compilations,
            "evictions": self.evictions,
            "drift_purges": self.drift_purges,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "routing_epoch_invalidations": self.routing_epoch_invalidations,
            "current_routing_epoch": self.current_routing_epoch,
        }


class EditionArtifactPool(Generic[ArtifactT]):
    """Bounded, thread-safe LRU pool keyed by edition identity with per-edition result caches.

    Concurrency model (ThreadingHTTPServer workers): every read/write is guarded by one
    ``threading.RLock``. A request resolves its immutable edition snapshot before touching the pool,
    so a whole request reads one edition's graph + table + cache; it can never observe a half-swapped
    mixed graph (TRAP-60). Compiled artifacts are immutable once published, and slot/cache mutation is
    confined to the lock.
    """

    def __init__(
        self,
        compile_fn: Callable[[EditionSnapshot], ArtifactT],
        max_resident_editions: int = 2,
        max_cache_entries_per_edition: int = 256,
        pool_name: str = "edition-pool",
    ) -> None:
        self._compile_fn = compile_fn
        self._max_resident = max(1, int(max_resident_editions))
        self._max_cache = max(8, int(max_cache_entries_per_edition))
        self._pool_name = pool_name
        self._lock = threading.RLock()
        # key: (edition_version, edition_id, config_hash) -> EditionSlot, LRU ordered by access
        self._slots: "OrderedDict[tuple[int, str, str], EditionSlot[ArtifactT]]" = OrderedDict()
        self._compilations = 0
        self._evictions = 0
        self._epoch_invalidations = 0
        self._drift_purges = 0
        self._cache_hits = 0
        self._cache_misses = 0
        self._routing_epoch = 0

    @property
    def name(self) -> str:
        return self._pool_name

    @property
    def max_resident_editions(self) -> int:
        return self._max_resident

    @property
    def routing_epoch(self) -> int:
        with self._lock:
            return self._routing_epoch

    @staticmethod
    def _key_for(edition: EditionSnapshot) -> tuple[int, str, str]:
        return (edition.edition_version, edition.edition_id, edition.config_hash)

    def advance_routing_epoch(self) -> int:
        """Advance the monotonic routing epoch after a canary/rollback pointer switch.

        Derived caches produced under older routing epochs are dropped lazily on the next touch of
        their slot (TRAP-61), so a switch back to the stable edition immediately invalidates every
        rewrite/compliance result the withdrawn canary edition left behind.
        """
        with self._lock:
            self._routing_epoch += 1
            return self._routing_epoch

    def get_slot(self, edition: EditionSnapshot) -> EditionSlot[ArtifactT]:
        """Return the resident slot for edition, compiling and LRU-evicting under the lock."""
        key = self._key_for(edition)
        with self._lock:
            slot = self._slots.get(key)
            if slot is not None:
                # TRAP-61: a routing switch (withdraw/rollback) invalidates stale derived caches.
                if slot.routing_epoch < self._routing_epoch:
                    self._epoch_invalidations += 1
                    slot = EditionSlot(
                        edition_id=slot.edition_id,
                        edition_version=slot.edition_version,
                        config_hash=slot.config_hash,
                        artifact=slot.artifact,
                        cache=OrderedDict(),
                        routing_epoch=self._routing_epoch,
                    )
                    self._slots[key] = slot
                self._slots.move_to_end(key)
                return slot

            artifact = self._compile_fn(edition)
            self._compilations += 1
            # A new edition binding while another generation was resident is the pool equivalent of
            # the legacy single-binding cache flush (TRAP-54 edition drift).
            if self._slots:
                self._drift_purges += 1
            slot = EditionSlot(
                edition_id=edition.edition_id,
                edition_version=edition.edition_version,
                config_hash=edition.config_hash,
                artifact=artifact,
                cache=OrderedDict(),
                routing_epoch=self._routing_epoch,
            )
            self._slots[key] = slot
            while len(self._slots) > self._max_resident:
                self._slots.popitem(last=False)
                self._evictions += 1
            return slot

    def read_cached(self, edition: EditionSnapshot, cache_key: tuple) -> object | None:
        """Return a cached derived result for the edition, or None on miss/epoch invalidation."""
        key = self._key_for(edition)
        with self._lock:
            slot = self._slots.get(key)
            if slot is None or slot.routing_epoch < self._routing_epoch:
                # Missing slot or stale epoch: caller must go through get_slot + recompute.
                self._cache_misses += 1
                return None
            cached = slot.cache.get(cache_key)
            if cached is None:
                self._cache_misses += 1
                return None
            slot.cache.move_to_end(cache_key)
            self._cache_hits += 1
            return cached

    def write_cached(self, edition: EditionSnapshot, cache_key: tuple, value: object) -> None:
        """Store a derived result in the edition's own LRU cache, bounded per edition."""
        key = self._key_for(edition)
        with self._lock:
            slot = self._slots.get(key)
            if slot is None:
                # Slot should already exist via get_slot; guard defensively without a silent compile.
                return
            slot.cache[cache_key] = value
            while len(slot.cache) > self._max_cache:
                slot.cache.popitem(last=False)

    def invalidate_edition(self, edition: EditionSnapshot) -> bool:
        """Drop one edition's slot (compiled artifact + cache); returns whether something was removed."""
        key = self._key_for(edition)
        with self._lock:
            if key in self._slots:
                self._epoch_invalidations += 1
                del self._slots[key]
                return True
            return False

    def invalidate_all(self) -> int:
        """Drop every resident slot (used by explicit rollback/withdraw commands)."""
        with self._lock:
            removed = len(self._slots)
            if removed:
                self._epoch_invalidations += removed
                self._slots.clear()
            return removed

    def resident_edition_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(s.edition_id for s in self._slots.values())

    def last_resident_identity(self) -> tuple[str, str]:
        """Return ``(edition_id, config_hash)`` of the most recently accessed resident slot."""
        with self._lock:
            if not self._slots:
                return "", ""
            newest = next(reversed(self._slots.values()))
            return newest.edition_id, newest.config_hash

    def contains(self, edition: EditionSnapshot) -> bool:
        with self._lock:
            return self._key_for(edition) in self._slots

    def telemetry(self) -> EditionPoolTelemetry:
        with self._lock:
            return EditionPoolTelemetry(
                pool_name=self._pool_name,
                max_resident_editions=self._max_resident,
                resident_edition_ids=tuple(s.edition_id for s in self._slots.values()),
                resident_versions=tuple(s.edition_version for s in self._slots.values()),
                total_cache_entries=sum(len(s.cache) for s in self._slots.values()),
                compilations=self._compilations,
                evictions=self._evictions,
                drift_purges=self._drift_purges,
                cache_hits=self._cache_hits,
                cache_misses=self._cache_misses,
                routing_epoch_invalidations=self._epoch_invalidations,
                current_routing_epoch=self._routing_epoch,
            )
