"""SQLite WAL connection registry, schema bootstrap, and atomic JSON persistence."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Iterator


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS lexicon_editions (
    edition_version INTEGER PRIMARY KEY,
    edition_id TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lexicon_pointer (
    pointer_id INTEGER PRIMARY KEY CHECK (pointer_id = 1),
    active_version INTEGER NOT NULL,
    canary_version INTEGER,
    canary_percent INTEGER NOT NULL DEFAULT 0,
    canary_salt TEXT NOT NULL DEFAULT 'bom-lexicon-canary-v1',
    updated_at_utc TEXT NOT NULL,
    FOREIGN KEY (active_version) REFERENCES lexicon_editions(edition_version),
    FOREIGN KEY (canary_version) REFERENCES lexicon_editions(edition_version)
);

CREATE TABLE IF NOT EXISTS rewrite_audit_records (
    audit_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    raw_query TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    edition_id TEXT NOT NULL,
    edition_version INTEGER NOT NULL,
    config_hash TEXT NOT NULL,
    eval_time_utc TEXT NOT NULL,
    decision TEXT NOT NULL,
    top_candidate TEXT NOT NULL,
    blocked_count INTEGER NOT NULL,
    output_hash TEXT NOT NULL,
    blocked_parts_json TEXT NOT NULL,
    rewrite_tree_json TEXT NOT NULL,
    ranking_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_edition ON rewrite_audit_records(edition_id, created_at_utc);
CREATE INDEX IF NOT EXISTS idx_audit_request ON rewrite_audit_records(request_id);
CREATE INDEX IF NOT EXISTS idx_audit_input_hash ON rewrite_audit_records(input_hash);
"""


def canonical_json_bytes(payload: Any) -> bytes:
    """Serialize data into deterministic UTF-8 JSON bytes for hashing and replay."""
    text = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return text.encode("utf-8")


def canonical_sha256(payload: Any) -> str:
    """Compute a deterministic SHA-256 hex digest over a JSON-serializable structure."""
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def atomic_write_json(target_path: str | Path, payload: Any, indent: int = 2) -> Path:
    """Write JSON via same-directory temp file + fsync + atomic os.replace."""
    destination = Path(target_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=indent) + "\n"
    raw_bytes = serialized.encode("utf-8")

    fd, temp_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=str(destination.parent),
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, destination)
    except Exception:
        with contextlib.suppress(OSError):
            temp_path.unlink()
        raise
    return destination


class WalRegistry:
    """Manages SQLite connections configured in WAL mode with strict locking semantics."""

    def __init__(self, db_path: str | Path, busy_timeout_ms: int = 5000) -> None:
        self._db_path = Path(db_path)
        self._busy_timeout_ms = max(500, int(busy_timeout_ms))
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize_schema()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def connect(self) -> sqlite3.Connection:
        """Open a SQLite connection with WAL mode, foreign keys, and busy timeout."""
        conn = sqlite3.connect(
            str(self._db_path),
            timeout=self._busy_timeout_ms / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms};")
        return conn

    def initialize_schema(self) -> None:
        """Ensure all edition control and audit ledger tables exist."""
        with self.immediate_transaction() as conn:
            for stmt in SCHEMA_SQL.strip().split(";"):
                cleaned = stmt.strip()
                if cleaned:
                    conn.execute(cleaned)

    @contextlib.contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a read-ready WAL connection and close it cleanly."""
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def immediate_transaction(self) -> Iterator[sqlite3.Connection]:
        """Run a write transaction under BEGIN IMMEDIATE to prevent lost updates."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def journal_mode(self) -> str:
        """Inspect the active SQLite journal mode for health and diagnostics."""
        with self.read_connection() as conn:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else "unknown"
