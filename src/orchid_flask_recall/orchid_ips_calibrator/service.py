"""IPS position debiasing, numerically stable LogSumExp/Softmax, and Helmholtz free energy OOD gate."""

from __future__ import annotations

import math
from typing import Iterable, Sequence

from .contracts import (
    CalibratedCandidate,
    CalibrationConfig,
    CalibrationResult,
    IpsCandidateInput,
)


def stable_logsumexp(logits: Sequence[float]) -> float:
    """Compute log(sum(exp(x_i))) safely using max-shift stabilization."""
    if not logits:
        raise ValueError("stable_logsumexp requires at least one logit")
    for val in logits:
        if math.isnan(val) or math.isinf(val):
            raise ValueError(f"Non-finite logit encountered: {val}")
    max_val = max(logits)
    sum_exp = sum(math.exp(x - max_val) for x in logits)
    return max_val + math.log(sum_exp)


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute temperature-scaled softmax probabilities without overflow or underflow."""
    if not logits:
        return []
    if temperature <= 0.0:
        raise ValueError(f"Temperature must be positive, got {temperature}")
    scaled = [float(x) / temperature for x in logits]
    lse = stable_logsumexp(scaled)
    probs = [math.exp(v - lse) for v in scaled]
    total = sum(probs)
    if total <= 0.0 or math.isnan(total):
        uniform = 1.0 / len(logits)
        return [uniform for _ in logits]
    return [p / total for p in probs]


def helmholtz_free_energy(logits: Sequence[float], temperature: float = 1.0) -> float:
    """Compute Helmholtz free energy E(x; T) = -T * logsumexp(logits / T)."""
    if not logits:
        return 0.0
    if temperature <= 0.0:
        raise ValueError(f"Temperature must be positive, got {temperature}")
    scaled = [float(x) / temperature for x in logits]
    return -temperature * stable_logsumexp(scaled)


def compute_ece(probs: Sequence[float], labels: Sequence[int], num_bins: int = 10) -> float:
    """Compute Expected Calibration Error across equal-width probability bins."""
    if len(probs) != len(labels):
        raise ValueError("probs and labels must have equal length")
    if not probs:
        return 0.0
    n_items = len(probs)
    ece = 0.0
    for bin_idx in range(num_bins):
        low = bin_idx / num_bins
        high = (bin_idx + 1) / num_bins
        if bin_idx == num_bins - 1:
            indices = [i for i, p in enumerate(probs) if low <= p <= high]
        else:
            indices = [i for i, p in enumerate(probs) if low <= p < high]
        if not indices:
            continue
        avg_conf = sum(probs[i] for i in indices) / len(indices)
        avg_acc = sum(1.0 if labels[i] else 0.0 for i in indices) / len(indices)
        ece += (len(indices) / n_items) * abs(avg_acc - avg_conf)
    return ece


class OrchidIpsCalibratorService:
    """Applies IPS debiasing, temperature calibration, and Helmholtz OOD rejection."""

    def __init__(
        self,
        config: CalibrationConfig | None = None,
        config_hash: str = "bootstrap-v1",
    ) -> None:
        self._config = config or CalibrationConfig()
        self._config_hash = config_hash
        self._cache: dict[tuple[str, tuple[tuple[str, float, int, float], ...]], CalibrationResult] = {}
        self._invalidation_count = 0
        self._cache_hits = 0
        self._cache_misses = 0

    @property
    def config_hash(self) -> str:
        return self._config_hash

    @property
    def invalidation_count(self) -> int:
        return self._invalidation_count

    def invalidate_cache(
        self,
        new_config_hash: str,
        new_config: CalibrationConfig | None = None,
    ) -> None:
        """Drop stale calibrated entries whenever rule or propensity versions change."""
        self._invalidation_count += 1
        self._cache.clear()
        self._config_hash = new_config_hash
        if new_config is not None:
            self._config = new_config

    def cache_stats(self) -> dict[str, int | str]:
        return {
            "config_hash": self._config_hash,
            "entries": len(self._cache),
            "hits": self._cache_hits,
            "misses": self._cache_misses,
            "invalidation_count": self._invalidation_count,
        }

    def position_propensity(self, position: int) -> float:
        """Estimate examination propensity p(pos) clamped at configured floor."""
        pos = max(1, int(position))
        raw_prop = 1.0 / (pos ** self._config.propensity_eta)
        return max(self._config.min_propensity, min(1.0, raw_prop))

    def compute_debiased_logit(self, item: IpsCandidateInput) -> tuple[float, float, float]:
        """Return (propensity, ips_weight, debiased_logit) for one candidate."""
        if item.explicit_logit is not None:
            prop = self.position_propensity(item.exposure_pos)
            return prop, 1.0 / prop, float(item.explicit_logit)

        prop = self.position_propensity(item.exposure_pos)
        ips_weight = 1.0 / prop
        ips_boost = self._config.ips_blend_alpha * math.log1p(max(0.0, item.historical_cvr) * ips_weight)
        if item.bm25_raw <= 0.0:
            # Zero lexical evidence lowers logit below the Helmholtz in-domain energy band
            logit = (item.fused_score * 8.0) - 2.0 + (0.15 * ips_boost)
            return prop, ips_weight, logit

        base_score = item.fused_score * self._config.logit_scale
        lexical_signal = math.log1p(item.bm25_raw)
        logit = base_score + 0.85 * lexical_signal + ips_boost
        return prop, ips_weight, logit

    def calibrate_and_score(
        self,
        items: Iterable[IpsCandidateInput],
        temperature_override: float | None = None,
    ) -> CalibrationResult:
        """Debias positions, calibrate probabilities via shifted Softmax, and gate OOD inputs."""
        item_list = list(items)
        if not item_list:
            return CalibrationResult(
                config_hash=self._config_hash,
                candidates=(),
                free_energy=0.0,
                ood_threshold=self._config.ood_energy_threshold,
                is_ood=True,
                rejection_reason="EMPTY_CANDIDATE_POOL",
                from_cache=False,
            )

        signature = (
            self._config_hash,
            tuple(
                (
                    c.lot_id,
                    round(c.explicit_logit if c.explicit_logit is not None else c.fused_score, 8),
                    c.exposure_pos,
                    round(c.bm25_raw, 6),
                )
                for c in item_list
            ),
        )
        if temperature_override is None and signature in self._cache:
            self._cache_hits += 1
            cached = self._cache[signature]
            return CalibrationResult(
                config_hash=cached.config_hash,
                candidates=cached.candidates,
                free_energy=cached.free_energy,
                ood_threshold=cached.ood_threshold,
                is_ood=cached.is_ood,
                rejection_reason=cached.rejection_reason,
                from_cache=True,
            )

        self._cache_misses += 1
        temp = temperature_override if temperature_override is not None else self._config.temperature
        raw_tuples = [self.compute_debiased_logit(item) for item in item_list]
        logits = [t[2] for t in raw_tuples]
        probs = stable_softmax(logits, temperature=temp)
        free_energy = helmholtz_free_energy(logits, temperature=temp)

        paired = []
        for item, (prop, ips_w, logit), prob in zip(item_list, raw_tuples, probs):
            paired.append(
                CalibratedCandidate(
                    lot_id=item.lot_id,
                    exposure_pos=item.exposure_pos,
                    propensity=prop,
                    ips_weight=ips_w,
                    debiased_logit=logit,
                    calibrated_prob=prob,
                )
            )
        paired.sort(key=lambda c: (-c.debiased_logit, c.lot_id))

        top_prob = paired[0].calibrated_prob if paired else 0.0
        is_ood = False
        rejection_reason: str | None = None
        if free_energy > self._config.ood_energy_threshold:
            is_ood = True
            rejection_reason = "OOD_HIGH_FREE_ENERGY"
        elif top_prob < self._config.min_top_prob and len(paired) <= 5:
            is_ood = True
            rejection_reason = "OOD_FLAT_PROBABILITY_DISTRIBUTION"

        result = CalibrationResult(
            config_hash=self._config_hash,
            candidates=tuple(paired),
            free_energy=free_energy,
            ood_threshold=self._config.ood_energy_threshold,
            is_ood=is_ood,
            rejection_reason=rejection_reason,
            from_cache=False,
        )
        if temperature_override is None:
            self._cache[signature] = result
        return result
