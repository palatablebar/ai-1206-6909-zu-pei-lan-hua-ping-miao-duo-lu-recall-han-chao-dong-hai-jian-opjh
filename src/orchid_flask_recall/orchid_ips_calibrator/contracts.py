"""Data contracts for IPS position debiasing, probability calibration, and OOD rejection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CalibrationConfig:
    """Parameters governing IPS propensity weighting, temperature scaling, and OOD energy gate."""

    propensity_eta: float = 0.65
    min_propensity: float = 0.08
    ips_blend_alpha: float = 0.35
    temperature: float = 1.15
    ood_energy_threshold: float = -2.20
    min_top_prob: float = 0.08
    logit_scale: float = 120.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CalibrationConfig:
        return cls(
            propensity_eta=float(data.get("propensity_eta", 0.65)),
            min_propensity=max(1e-4, float(data.get("min_propensity", 0.08))),
            ips_blend_alpha=float(data.get("ips_blend_alpha", 0.35)),
            temperature=max(1e-3, float(data.get("temperature", 1.15))),
            ood_energy_threshold=float(data.get("ood_energy_threshold", -1.35)),
            min_top_prob=float(data.get("min_top_prob", 0.08)),
            logit_scale=float(data.get("logit_scale", 120.0)),
        )


@dataclass(frozen=True)
class IpsCandidateInput:
    """Candidate record fed into IPS debiasing and calibration."""

    lot_id: str
    fused_score: float
    exposure_pos: int
    historical_cvr: float
    bm25_raw: float = 0.0
    explicit_logit: float | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> IpsCandidateInput:
        raw_logit = data.get("explicit_logit")
        return cls(
            lot_id=str(data["lot_id"]),
            fused_score=float(data.get("fused_score", 0.0)),
            exposure_pos=max(1, int(data.get("exposure_pos", 1))),
            historical_cvr=float(data.get("historical_cvr", 0.35)),
            bm25_raw=float(data.get("bm25_raw", 0.0)),
            explicit_logit=float(raw_logit) if raw_logit is not None else None,
        )


@dataclass(frozen=True)
class CalibratedCandidate:
    """Single calibrated lot with IPS weight, debiased logit, and calibrated probability."""

    lot_id: str
    exposure_pos: int
    propensity: float
    ips_weight: float
    debiased_logit: float
    calibrated_prob: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "exposure_pos": self.exposure_pos,
            "propensity": round(self.propensity, 6),
            "ips_weight": round(self.ips_weight, 6),
            "debiased_logit": round(self.debiased_logit, 6),
            "calibrated_prob": round(self.calibrated_prob, 8),
        }


@dataclass(frozen=True)
class CalibrationResult:
    """Full IPS calibration and Helmholtz OOD decision bundle."""

    config_hash: str
    candidates: tuple[CalibratedCandidate, ...]
    free_energy: float
    ood_threshold: float
    is_ood: bool
    rejection_reason: str | None
    from_cache: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "candidates": [c.to_dict() for c in self.candidates],
            "free_energy": round(self.free_energy, 6),
            "ood_threshold": self.ood_threshold,
            "is_ood": self.is_ood,
            "rejection_reason": self.rejection_reason,
            "from_cache": self.from_cache,
        }
