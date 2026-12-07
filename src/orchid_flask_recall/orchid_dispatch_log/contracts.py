"""Data contracts for orchid dispatch/embargo audit ledger and chain verification."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DispatchRecordRequest:
    """Inbound release or block decision to append to the dispatch ledger."""

    query_id: str
    lot_id: str
    cultivar: str
    bench_zone: str
    decision_status: str
    flasks_allocated: int
    reason_code: str
    reason_detail: str
    config_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "lot_id": self.lot_id,
            "cultivar": self.cultivar,
            "bench_zone": self.bench_zone,
            "decision_status": self.decision_status,
            "flasks_allocated": self.flasks_allocated,
            "reason_code": self.reason_code,
            "reason_detail": self.reason_detail,
            "config_hash": self.config_hash,
        }


@dataclass(frozen=True)
class DispatchLedgerEntry:
    """Hash-chained immutable ledger row persisted in SQLite WAL."""

    seq_id: int
    query_id: str
    lot_id: str
    cultivar: str
    bench_zone: str
    decision_status: str
    flasks_allocated: int
    reason_code: str
    reason_detail: str
    config_hash: str
    prev_digest: str
    entry_digest: str
    recorded_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq_id": self.seq_id,
            "query_id": self.query_id,
            "lot_id": self.lot_id,
            "cultivar": self.cultivar,
            "bench_zone": self.bench_zone,
            "decision_status": self.decision_status,
            "flasks_allocated": self.flasks_allocated,
            "reason_code": self.reason_code,
            "reason_detail": self.reason_detail,
            "config_hash": self.config_hash,
            "prev_digest": self.prev_digest,
            "entry_digest": self.entry_digest,
            "recorded_at_utc": self.recorded_at_utc,
        }


@dataclass(frozen=True)
class DispatchAuditSummary:
    """Aggregated summary of released and intercepted flask lots."""

    config_hash: str
    total_entries: int
    released_count: int
    blocked_count: int
    total_released_flasks: int
    from_cache: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "total_entries": self.total_entries,
            "released_count": self.released_count,
            "blocked_count": self.blocked_count,
            "total_released_flasks": self.total_released_flasks,
            "from_cache": self.from_cache,
        }


@dataclass(frozen=True)
class ChainVerificationResult:
    """Verification status over the SHA-256 hash chain."""

    valid: bool
    checked_entries: int
    broken_seq_id: int | None = None
    reason: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "checked_entries": self.checked_entries,
            "broken_seq_id": self.broken_seq_id,
            "reason": self.reason,
        }
