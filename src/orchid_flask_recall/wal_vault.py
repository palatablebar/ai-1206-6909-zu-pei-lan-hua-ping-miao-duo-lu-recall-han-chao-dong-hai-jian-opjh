"""SQLite WAL connection and optimistic-lock transaction primitives."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class WalConcurrencyConflict(RuntimeError):
    """Raised when an optimistic version check fails inside BEGIN IMMEDIATE."""

    def __init__(self, expected_version: int, actual_version: int, detail: str = "") -> None:
        self.expected_version = expected_version
        self.actual_version = actual_version
        msg = (
            f"Optimistic lock mismatch: expected version {expected_version}, "
            f"actual version {actual_version}"
        )
        if detail:
            msg = f"{msg} ({detail})"
        super().__init__(msg)


def canonical_json_hash(payload: Any) -> str:
    """Compute a deterministic SHA-256 hex digest over a JSON-serializable payload."""
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class WalDatabase:
    """Thin SQLite WAL wrapper supporting immediate write transactions."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_pragmas()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_pragmas(self) -> None:
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")

    @contextmanager
    def immediate_transaction(self) -> Iterator[sqlite3.Connection]:
        """Acquire a RESERVED/EXCLUSIVE write lock upfront to serialize writers."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @contextmanager
    def read_session(self) -> Iterator[sqlite3.Connection]:
        """Provide a consistent snapshot reader connection."""
        conn = self.connect()
        try:
            conn.execute("BEGIN")
            yield conn
            conn.execute("ROLLBACK")
        finally:
            conn.close()

    def ensure_schema(self, ddl_statements: list[str]) -> None:
        """Apply idempotent DDL statements inside an immediate transaction."""
        with self.immediate_transaction() as conn:
            for ddl in ddl_statements:
                conn.execute(ddl)
