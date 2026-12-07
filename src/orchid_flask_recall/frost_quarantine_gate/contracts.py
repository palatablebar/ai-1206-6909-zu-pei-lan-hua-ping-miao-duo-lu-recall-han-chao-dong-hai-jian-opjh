"""Data contracts for cold-wave frost lockdown and phytosanitary embargo arbitration."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

CATEGORY_PRIORITY: dict[str, int] = {
    "QUARANTINE_EMBARGO": 100,
    "FROST_LOCKDOWN": 70,
    "EXPIRY_GUARD": 50,
    "BASELINE_RELEASE": 10,
}


@dataclass(frozen=True)
class QuarantineFrostRule:
    """Single regional phytosanitary embargo or cold-wave frost protection rule."""

    rule_id: str
    category: str
    priority: int
    region_pattern: str
    genus_pattern: str
    min_safe_temp_c: float
    hard_freeze_floor_c: float
    min_shelf_days: int
    allow_heated_pack: bool
    effective_from: str
    effective_until: str
    reason: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QuarantineFrostRule:
        category = str(data["category"]).upper()
        default_prio = CATEGORY_PRIORITY.get(category, 10)
        return cls(
            rule_id=str(data["rule_id"]),
            category=category,
            priority=int(data.get("priority", default_prio)),
            region_pattern=str(data.get("region_pattern", "*")),
            genus_pattern=str(data.get("genus_pattern", "*")),
            min_safe_temp_c=float(data.get("min_safe_temp_c", 4.0)),
            hard_freeze_floor_c=float(data.get("hard_freeze_floor_c", -2.0)),
            min_shelf_days=int(data.get("min_shelf_days", 7)),
            allow_heated_pack=bool(data.get("allow_heated_pack", True)),
            effective_from=str(data.get("effective_from", "2026-01-01T00:00:00Z")),
            effective_until=str(data.get("effective_until", "2027-01-01T00:00:00Z")),
            reason=str(data.get("reason", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "category": self.category,
            "priority": self.priority,
            "region_pattern": self.region_pattern,
            "genus_pattern": self.genus_pattern,
            "min_safe_temp_c": self.min_safe_temp_c,
            "hard_freeze_floor_c": self.hard_freeze_floor_c,
            "min_shelf_days": self.min_shelf_days,
            "allow_heated_pack": self.allow_heated_pack,
            "effective_from": self.effective_from,
            "effective_until": self.effective_until,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class GateCheckInput:
    """Lot and transit weather parameters evaluated by the arbitration gate."""

    lot_id: str
    genus: str
    origin_region: str
    destination_region: str
    forecast_temp_c: float
    shelf_days_left: int
    lot_min_safe_temp_c: float = 4.0
    heated_pack: bool = False
    check_time_utc: str = "2026-12-05T12:00:00Z"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GateCheckInput:
        return cls(
            lot_id=str(data["lot_id"]),
            genus=str(data["genus"]),
            origin_region=str(data.get("origin_region", "SOUTH_WARM")),
            destination_region=str(data.get("destination_region", "EAST_COAST")),
            forecast_temp_c=float(data.get("forecast_temp_c", 15.0)),
            shelf_days_left=int(data.get("shelf_days_left", 20)),
            lot_min_safe_temp_c=float(data.get("lot_min_safe_temp_c", 4.0)),
            heated_pack=bool(data.get("heated_pack", False)),
            check_time_utc=str(data.get("check_time_utc", "2026-12-05T12:00:00Z")),
        )


@dataclass(frozen=True)
class GateDecision:
    """Deterministic arbitration verdict with triggered rule hierarchy and conflict log."""

    lot_id: str
    verdict: str
    is_dispatchable: bool
    winning_rule_id: str
    winning_category: str
    winning_priority: int
    reason_code: str
    reason_detail: str
    config_hash: str
    triggered_rules: tuple[str, ...] = field(default_factory=tuple)
    overridden_rules: tuple[str, ...] = field(default_factory=tuple)
    from_cache: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "verdict": self.verdict,
            "is_dispatchable": self.is_dispatchable,
            "winning_rule_id": self.winning_rule_id,
            "winning_category": self.winning_category,
            "winning_priority": self.winning_priority,
            "reason_code": self.reason_code,
            "reason_detail": self.reason_detail,
            "config_hash": self.config_hash,
            "triggered_rules": list(self.triggered_rules),
            "overridden_rules": list(self.overridden_rules),
            "from_cache": self.from_cache,
        }
