"""Dispatch ledger persistence, SHA-256 hash chaining, cache invalidation, and atomic JSON export."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ..wal_vault import WalDatabase, canonical_json_hash
from .contracts import (
    ChainVerificationResult,
    DispatchAuditSummary,
    DispatchLedgerEntry,
    DispatchRecordRequest,
)

GENESIS_DIGEST = "0" * 64

DISPATCH_LEDGER_DDL = [
    """
    CREATE TABLE IF NOT EXISTS dispatch_ledger (
        seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
        query_id TEXT NOT NULL,
        lot_id TEXT NOT NULL,
        cultivar TEXT NOT NULL,
        bench_zone TEXT NOT NULL,
        decision_status TEXT NOT NULL,
        flasks_allocated INTEGER NOT NULL,
        reason_code TEXT NOT NULL,
        reason_detail TEXT NOT NULL,
        config_hash TEXT NOT NULL,
        prev_digest TEXT NOT NULL,
        entry_digest TEXT NOT NULL,
        recorded_at_utc TEXT NOT NULL
    )
    """,
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def atomic_write_json(target_path: str | Path, payload: Any) -> Path:
    """Serialize JSON to a same-directory temp file, fsync, and atomically swap via os.replace."""
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return target


class OrchidDispatchLogService:
    """Records tamper-evident orchid flask dispatch/embargo entries and exports snapshots atomically."""

    def __init__(self, db_path: str | Path, config_hash: str = "bootstrap-v1") -> None:
        self._db = WalDatabase(db_path)
        self._db.ensure_schema(DISPATCH_LEDGER_DDL)
        self._config_hash = config_hash
        self._summary_cache: dict[str, DispatchAuditSummary] = {}
        self._invalidation_count = 0

    @property
    def config_hash(self) -> str:
        return self._config_hash

    @property
    def invalidation_count(self) -> int:
        return self._invalidation_count

    def invalidate_cache(self, new_config_hash: str) -> None:
        """Invalidate materialized ledger summary caches when rule version changes."""
        self._invalidation_count += 1
        self._summary_cache.clear()
        self._config_hash = new_config_hash

    def cache_stats(self) -> dict[str, int | str]:
        return {
            "config_hash": self._config_hash,
            "entries": len(self._summary_cache),
            "invalidation_count": self._invalidation_count,
        }

    def append_entries(self, requests: Iterable[DispatchRecordRequest]) -> list[DispatchLedgerEntry]:
        """Append one or more ledger decisions inside a single WAL immediate transaction."""
        req_list = list(requests)
        if not req_list:
            return []

        created: list[DispatchLedgerEntry] = []
        with self._db.immediate_transaction() as conn:
            tail = conn.execute(
                "SELECT entry_digest FROM dispatch_ledger ORDER BY seq_id DESC LIMIT 1"
            ).fetchone()
            prev_digest = str(tail["entry_digest"]) if tail is not None else GENESIS_DIGEST

            for req in req_list:
                now_iso = _utc_now_iso()
                payload = {
                    "query_id": req.query_id,
                    "lot_id": req.lot_id,
                    "cultivar": req.cultivar,
                    "bench_zone": req.bench_zone,
                    "decision_status": req.decision_status,
                    "flasks_allocated": req.flasks_allocated,
                    "reason_code": req.reason_code,
                    "reason_detail": req.reason_detail,
                    "config_hash": req.config_hash,
                    "prev_digest": prev_digest,
                    "recorded_at_utc": now_iso,
                }
                entry_digest = canonical_json_hash(payload)
                cursor = conn.execute(
                    """
                    INSERT INTO dispatch_ledger (
                        query_id, lot_id, cultivar, bench_zone, decision_status,
                        flasks_allocated, reason_code, reason_detail, config_hash,
                        prev_digest, entry_digest, recorded_at_utc
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        req.query_id,
                        req.lot_id,
                        req.cultivar,
                        req.bench_zone,
                        req.decision_status,
                        req.flasks_allocated,
                        req.reason_code,
                        req.reason_detail,
                        req.config_hash,
                        prev_digest,
                        entry_digest,
                        now_iso,
                    ),
                )
                seq_id = int(cursor.lastrowid)
                created.append(
                    DispatchLedgerEntry(
                        seq_id=seq_id,
                        query_id=req.query_id,
                        lot_id=req.lot_id,
                        cultivar=req.cultivar,
                        bench_zone=req.bench_zone,
                        decision_status=req.decision_status,
                        flasks_allocated=req.flasks_allocated,
                        reason_code=req.reason_code,
                        reason_detail=req.reason_detail,
                        config_hash=req.config_hash,
                        prev_digest=prev_digest,
                        entry_digest=entry_digest,
                        recorded_at_utc=now_iso,
                    )
                )
                prev_digest = entry_digest

        self._summary_cache.clear()
        return created

    def list_entries(self, query_id: str | None = None, limit: int = 100) -> list[DispatchLedgerEntry]:
        """Query persisted ledger rows optionally filtered by query_id."""
        with self._db.read_session() as conn:
            if query_id is not None:
                rows = conn.execute(
                    "SELECT * FROM dispatch_ledger WHERE query_id = ? ORDER BY seq_id ASC LIMIT ?",
                    (query_id, max(1, limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM dispatch_ledger ORDER BY seq_id ASC LIMIT ?",
                    (max(1, limit),),
                ).fetchall()
            return [self._row_to_entry(r) for r in rows]

    def get_summary(self, config_hash: str | None = None) -> DispatchAuditSummary:
        """Return cached or freshly computed summary bound to active config_hash."""
        key = config_hash or self._config_hash
        cached = self._summary_cache.get(key)
        if cached is not None:
            return DispatchAuditSummary(
                config_hash=cached.config_hash,
                total_entries=cached.total_entries,
                released_count=cached.released_count,
                blocked_count=cached.blocked_count,
                total_released_flasks=cached.total_released_flasks,
                from_cache=True,
            )

        with self._db.read_session() as conn:
            rows = conn.execute(
                "SELECT decision_status, flasks_allocated FROM dispatch_ledger"
            ).fetchall()

        released_count = 0
        blocked_count = 0
        total_flasks = 0
        for row in rows:
            status = str(row["decision_status"])
            if status in {"RELEASE", "ALLOW_INSULATED", "RELEASED"}:
                released_count += 1
                total_flasks += int(row["flasks_allocated"])
            else:
                blocked_count += 1

        summary = DispatchAuditSummary(
            config_hash=key,
            total_entries=len(rows),
            released_count=released_count,
            blocked_count=blocked_count,
            total_released_flasks=total_flasks,
            from_cache=False,
        )
        self._summary_cache[key] = summary
        return summary

    def verify_chain(self) -> ChainVerificationResult:
        """Verify cryptographic integrity of every row in the dispatch ledger."""
        with self._db.read_session() as conn:
            rows = conn.execute("SELECT * FROM dispatch_ledger ORDER BY seq_id ASC").fetchall()

        expected_prev = GENESIS_DIGEST
        for row in rows:
            seq_id = int(row["seq_id"])
            if str(row["prev_digest"]) != expected_prev:
                return ChainVerificationResult(
                    valid=False,
                    checked_entries=seq_id,
                    broken_seq_id=seq_id,
                    reason="PREV_DIGEST_MISMATCH",
                )
            payload = {
                "query_id": str(row["query_id"]),
                "lot_id": str(row["lot_id"]),
                "cultivar": str(row["cultivar"]),
                "bench_zone": str(row["bench_zone"]),
                "decision_status": str(row["decision_status"]),
                "flasks_allocated": int(row["flasks_allocated"]),
                "reason_code": str(row["reason_code"]),
                "reason_detail": str(row["reason_detail"]),
                "config_hash": str(row["config_hash"]),
                "prev_digest": str(row["prev_digest"]),
                "recorded_at_utc": str(row["recorded_at_utc"]),
            }
            computed = canonical_json_hash(payload)
            if computed != str(row["entry_digest"]):
                return ChainVerificationResult(
                    valid=False,
                    checked_entries=seq_id,
                    broken_seq_id=seq_id,
                    reason="ENTRY_DIGEST_TAMPERED",
                )
            expected_prev = computed

        return ChainVerificationResult(valid=True, checked_entries=len(rows), broken_seq_id=None, reason="OK")

    def export_manifest_json(self, output_path: str | Path, query_id: str | None = None) -> dict[str, Any]:
        """Export ledger entries, summary, and chain verification to an atomic JSON file."""
        entries = self.list_entries(query_id=query_id, limit=5000)
        summary = self.get_summary()
        chain = self.verify_chain()
        document = {
            "config_hash": self._config_hash,
            "exported_at_utc": _utc_now_iso(),
            "summary": summary.to_dict(),
            "chain_verification": chain.to_dict(),
            "entries": [e.to_dict() for e in entries],
        }
        written_path = atomic_write_json(output_path, document)
        return {
            "output_path": str(written_path),
            "entry_count": len(entries),
            "chain_valid": chain.valid,
            "config_hash": self._config_hash,
        }

    def _row_to_entry(self, row: Any) -> DispatchLedgerEntry:
        return DispatchLedgerEntry(
            seq_id=int(row["seq_id"]),
            query_id=str(row["query_id"]),
            lot_id=str(row["lot_id"]),
            cultivar=str(row["cultivar"]),
            bench_zone=str(row["bench_zone"]),
            decision_status=str(row["decision_status"]),
            flasks_allocated=int(row["flasks_allocated"]),
            reason_code=str(row["reason_code"]),
            reason_detail=str(row["reason_detail"]),
            config_hash=str(row["config_hash"]),
            prev_digest=str(row["prev_digest"]),
            entry_digest=str(row["entry_digest"]),
            recorded_at_utc=str(row["recorded_at_utc"]),
        )
