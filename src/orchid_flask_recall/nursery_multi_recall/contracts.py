"""Data contracts for orchid flask catalog lots and multi-channel recall results."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class FlaskLotRecord:
    """Single sterile tissue-culture flask inventory lot in the nursery."""

    lot_id: str
    cultivar: str
    genus: str
    color: str
    generation: str
    medium: str
    bench_zone: str
    origin_region: str
    plantlets_per_flask: int
    available_flasks: int
    opt_temp_c: float
    min_safe_temp_c: float
    lux_klux: float
    humidity_rh: float
    osmolarity_ms: float
    shelf_days_left: int
    exposure_pos: int
    historical_cvr: float
    co_cultivars: tuple[str, ...] = field(default_factory=tuple)
    notes: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FlaskLotRecord:
        return cls(
            lot_id=str(data["lot_id"]),
            cultivar=str(data["cultivar"]),
            genus=str(data["genus"]),
            color=str(data["color"]),
            generation=str(data["generation"]),
            medium=str(data["medium"]),
            bench_zone=str(data["bench_zone"]),
            origin_region=str(data["origin_region"]),
            plantlets_per_flask=int(data["plantlets_per_flask"]),
            available_flasks=int(data["available_flasks"]),
            opt_temp_c=float(data["opt_temp_c"]),
            min_safe_temp_c=float(data["min_safe_temp_c"]),
            lux_klux=float(data["lux_klux"]),
            humidity_rh=float(data["humidity_rh"]),
            osmolarity_ms=float(data["osmolarity_ms"]),
            shelf_days_left=int(data["shelf_days_left"]),
            exposure_pos=max(1, int(data.get("exposure_pos", 1))),
            historical_cvr=float(data.get("historical_cvr", 0.35)),
            co_cultivars=tuple(str(item) for item in data.get("co_cultivars", ())),
            notes=str(data.get("notes", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "cultivar": self.cultivar,
            "genus": self.genus,
            "color": self.color,
            "generation": self.generation,
            "medium": self.medium,
            "bench_zone": self.bench_zone,
            "origin_region": self.origin_region,
            "plantlets_per_flask": self.plantlets_per_flask,
            "available_flasks": self.available_flasks,
            "opt_temp_c": self.opt_temp_c,
            "min_safe_temp_c": self.min_safe_temp_c,
            "lux_klux": self.lux_klux,
            "humidity_rh": self.humidity_rh,
            "osmolarity_ms": self.osmolarity_ms,
            "shelf_days_left": self.shelf_days_left,
            "exposure_pos": self.exposure_pos,
            "historical_cvr": self.historical_cvr,
            "co_cultivars": list(self.co_cultivars),
            "notes": self.notes,
        }


@dataclass(frozen=True)
class ChannelFusionWeights:
    """Channel weights and fusion strategy configuration."""

    bm25: float = 0.60
    thermo_light: float = 0.22
    shelf_affinity: float = 0.18
    rrf_k: int = 6
    fusion_mode: str = "rrf"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChannelFusionWeights:
        weights = data.get("channel_weights", data)
        return cls(
            bm25=float(weights.get("bm25", 0.45)),
            thermo_light=float(weights.get("thermo_light", 0.30)),
            shelf_affinity=float(weights.get("shelf_affinity", 0.25)),
            rrf_k=max(1, int(data.get("rrf_k", 60))),
            fusion_mode=str(data.get("fusion_mode", "rrf")).lower(),
        )


@dataclass(frozen=True)
class RecallCandidate:
    """Single recalled lot with raw channel scores, per-channel ranks, and fused score."""

    lot: FlaskLotRecord
    bm25_raw: float
    thermo_raw: float
    shelf_raw: float
    bm25_rank: int
    thermo_rank: int
    shelf_rank: int
    fused_score: float
    fusion_mode: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot.lot_id,
            "cultivar": self.lot.cultivar,
            "genus": self.lot.genus,
            "bench_zone": self.lot.bench_zone,
            "origin_region": self.lot.origin_region,
            "bm25_raw": round(self.bm25_raw, 6),
            "thermo_raw": round(self.thermo_raw, 6),
            "shelf_raw": round(self.shelf_raw, 6),
            "bm25_rank": self.bm25_rank,
            "thermo_rank": self.thermo_rank,
            "shelf_rank": self.shelf_rank,
            "fused_score": round(self.fused_score, 8),
            "fusion_mode": self.fusion_mode,
        }


@dataclass(frozen=True)
class RecallResult:
    """Output bundle from three-channel recall and scale-invariant fusion."""

    query_id: str
    candidates: tuple[RecallCandidate, ...]
    total_catalog_size: int
    fusion_mode: str
    status_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "candidates": [c.to_dict() for c in self.candidates],
            "total_catalog_size": self.total_catalog_size,
            "fusion_mode": self.fusion_mode,
            "status_code": self.status_code,
        }
