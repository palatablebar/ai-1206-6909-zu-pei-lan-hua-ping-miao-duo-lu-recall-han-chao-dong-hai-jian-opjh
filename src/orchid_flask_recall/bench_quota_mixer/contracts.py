"""Data contracts for exact integer nursery bench quota conservation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class BenchQuotaItem:
    """Integer quota allocated to one nursery bench zone or cultivar group."""

    group_key: str
    weight: float
    capacity_cap: int
    allocated_flasks: int
    exact_share: str
    remainder: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_key": self.group_key,
            "weight": self.weight,
            "capacity_cap": self.capacity_cap,
            "allocated_flasks": self.allocated_flasks,
            "exact_share": self.exact_share,
            "remainder": self.remainder,
        }


@dataclass(frozen=True)
class LotPickCandidate:
    """Dispatchable lot candidate available for bench quota picking."""

    lot_id: str
    bench_zone: str
    cultivar: str
    available_flasks: int
    calibrated_score: float

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LotPickCandidate:
        return cls(
            lot_id=str(data["lot_id"]),
            bench_zone=str(data["bench_zone"]),
            cultivar=str(data.get("cultivar", "")),
            available_flasks=max(0, int(data["available_flasks"])),
            calibrated_score=float(data.get("calibrated_score", 0.0)),
        )


@dataclass(frozen=True)
class LotPickPlan:
    """Concrete integer flask count picked from a single nursery lot."""

    lot_id: str
    bench_zone: str
    cultivar: str
    picked_flasks: int
    available_flasks: int
    calibrated_score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "bench_zone": self.bench_zone,
            "cultivar": self.cultivar,
            "picked_flasks": self.picked_flasks,
            "available_flasks": self.available_flasks,
            "calibrated_score": round(self.calibrated_score, 6),
        }


@dataclass(frozen=True)
class QuotaAllocationResult:
    """Complete integer quota plan with conservation verification."""

    requested_total: int
    effective_target: int
    allocated_total: int
    conservation_drift: int
    bench_allocations: tuple[BenchQuotaItem, ...]
    lot_picks: tuple[LotPickPlan, ...] = field(default_factory=tuple)
    status_code: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_total": self.requested_total,
            "effective_target": self.effective_target,
            "allocated_total": self.allocated_total,
            "conservation_drift": self.conservation_drift,
            "bench_allocations": [b.to_dict() for b in self.bench_allocations],
            "lot_picks": [p.to_dict() for p in self.lot_picks],
            "status_code": self.status_code,
        }
