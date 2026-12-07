"""Data contracts for raw flask query normalization and parameter defaults."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DEFAULT_GENERATION = "F3"
DEFAULT_MEDIUM = "1/2MS"
DEFAULT_REQUESTED_FLASKS = 20
DEFAULT_SHELF_DAYS = 14
DEFAULT_REGION = "EAST_COAST"
DEFAULT_FORECAST_TEMP_C = 18.0
DEFAULT_TARGET_TEMP_C = 23.0
DEFAULT_TARGET_LUX_KLUX = 2.6
DEFAULT_TARGET_HUMIDITY_RH = 70.0


@dataclass(frozen=True)
class TokenSpan:
    """Normalized token linked back to exact character and byte offsets in raw text."""

    token: str
    raw_slice: str
    char_start: int
    char_end: int
    byte_start: int
    byte_end: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "token": self.token,
            "raw_slice": self.raw_slice,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "byte_start": self.byte_start,
            "byte_end": self.byte_end,
        }


@dataclass(frozen=True)
class FlaskQueryRequest:
    """Raw buyer or nursery scheduler inquiry payload."""

    query_id: str
    raw_text: str
    destination_region: str | None = None
    forecast_temp_c: float | None = None
    requested_flasks: int | None = None
    target_shelf_days: int | None = None
    heated_pack: bool = False
    target_temp_c: float | None = None
    target_lux_klux: float | None = None
    target_humidity_rh: float | None = None
    timestamp_utc: str = "2026-12-05T12:00:00Z"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FlaskQueryRequest:
        raw_flasks = data.get("requested_flasks")
        raw_shelf = data.get("target_shelf_days")
        raw_forecast = data.get("forecast_temp_c")
        return cls(
            query_id=str(data.get("query_id") or "Q-ANON"),
            raw_text=str(data.get("raw_text") or ""),
            destination_region=data.get("destination_region"),
            forecast_temp_c=float(raw_forecast) if raw_forecast is not None else None,
            requested_flasks=int(raw_flasks) if raw_flasks is not None else None,
            target_shelf_days=int(raw_shelf) if raw_shelf is not None else None,
            heated_pack=bool(data.get("heated_pack", False)),
            target_temp_c=float(data["target_temp_c"]) if data.get("target_temp_c") is not None else None,
            target_lux_klux=float(data["target_lux_klux"]) if data.get("target_lux_klux") is not None else None,
            target_humidity_rh=float(data["target_humidity_rh"]) if data.get("target_humidity_rh") is not None else None,
            timestamp_utc=str(data.get("timestamp_utc") or "2026-12-05T12:00:00Z"),
        )


@dataclass(frozen=True)
class NormalizedFlaskQuery:
    """Canonical structured query produced after cleaning, extraction, and defaults."""

    query_id: str
    raw_text: str
    cleaned_text: str
    tokens: tuple[str, ...]
    token_spans: tuple[TokenSpan, ...]
    genus: str | None
    cultivar_hints: tuple[str, ...]
    color: str | None
    generation: str
    medium: str
    destination_region: str
    forecast_temp_c: float
    requested_flasks: int
    target_shelf_days: int
    heated_pack: bool
    target_temp_c: float
    target_lux_klux: float
    target_humidity_rh: float
    timestamp_utc: str
    defaults_applied: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)
    is_empty_query: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "raw_text": self.raw_text,
            "cleaned_text": self.cleaned_text,
            "tokens": list(self.tokens),
            "token_spans": [span.to_dict() for span in self.token_spans],
            "genus": self.genus,
            "cultivar_hints": list(self.cultivar_hints),
            "color": self.color,
            "generation": self.generation,
            "medium": self.medium,
            "destination_region": self.destination_region,
            "forecast_temp_c": self.forecast_temp_c,
            "requested_flasks": self.requested_flasks,
            "target_shelf_days": self.target_shelf_days,
            "heated_pack": self.heated_pack,
            "target_temp_c": self.target_temp_c,
            "target_lux_klux": self.target_lux_klux,
            "target_humidity_rh": self.target_humidity_rh,
            "timestamp_utc": self.timestamp_utc,
            "defaults_applied": list(self.defaults_applied),
            "warnings": list(self.warnings),
            "is_empty_query": self.is_empty_query,
        }
