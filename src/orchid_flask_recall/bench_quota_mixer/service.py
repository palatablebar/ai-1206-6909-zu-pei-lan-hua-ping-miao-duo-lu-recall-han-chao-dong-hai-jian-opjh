"""Largest Remainder (Hamilton) integer quota allocation across nursery benches and cultivars."""

from __future__ import annotations

from decimal import Decimal, ROUND_DOWN, getcontext
from typing import Iterable

from .contracts import (
    BenchQuotaItem,
    LotPickCandidate,
    LotPickPlan,
    QuotaAllocationResult,
)

getcontext().prec = 28


class BenchQuotaMixerService:
    """Allocates exact integer flask counts with zero rounding drift and cap conservation."""

    def allocate_integer_quotas(
        self,
        total_quota: int,
        group_weights: dict[str, float],
        group_caps: dict[str, int] | None = None,
    ) -> tuple[dict[str, int], list[BenchQuotaItem]]:
        """Distribute total_quota integers via Largest Remainder subject to group_caps."""
        if total_quota < 0:
            raise ValueError(f"total_quota must be non-negative, got {total_quota}")
        if not group_weights:
            return {}, []

        keys = sorted(group_weights.keys())
        caps = {
            k: max(0, int(group_caps[k])) if (group_caps is not None and k in group_caps) else total_quota
            for k in keys
        }
        weights = {k: max(Decimal("0"), Decimal(str(group_weights[k]))) for k in keys}

        max_possible = sum(caps.values())
        target = min(total_quota, max_possible)
        if target == 0:
            zero_items = [
                BenchQuotaItem(
                    group_key=k,
                    weight=float(weights[k]),
                    capacity_cap=caps[k],
                    allocated_flasks=0,
                    exact_share="0",
                    remainder="0",
                )
                for k in keys
            ]
            return {k: 0 for k in keys}, zero_items

        # Iterative cap-aware water-filling followed by Largest Remainder on active groups
        locked: dict[str, int] = {}
        active_keys = [k for k in keys if caps[k] > 0 and weights[k] > 0]
        if not active_keys:
            # All positive-cap groups had zero weight; fall back to uniform weights on positive caps
            active_keys = [k for k in keys if caps[k] > 0]
            for k in active_keys:
                weights[k] = Decimal("1")

        remaining_target = target
        exact_shares: dict[str, Decimal] = {k: Decimal("0") for k in keys}
        remainders: dict[str, Decimal] = {k: Decimal("0") for k in keys}

        while active_keys and remaining_target > 0:
            weight_sum = sum(weights[k] for k in active_keys)
            if weight_sum <= 0:
                weight_sum = Decimal(len(active_keys))
                active_weights = {k: Decimal("1") for k in active_keys}
            else:
                active_weights = {k: weights[k] for k in active_keys}

            provisional: dict[str, Decimal] = {}
            capped_this_round: list[str] = []
            for k in active_keys:
                share = (Decimal(remaining_target) * active_weights[k]) / weight_sum
                provisional[k] = share
                if share >= Decimal(caps[k]):
                    capped_this_round.append(k)

            if capped_this_round:
                for k in capped_this_round:
                    locked[k] = caps[k]
                    exact_shares[k] = Decimal(caps[k])
                    remainders[k] = Decimal("0")
                    remaining_target -= caps[k]
                active_keys = [k for k in active_keys if k not in locked]
                continue

            floors: dict[str, int] = {}
            for k in active_keys:
                share = provisional[k]
                exact_shares[k] = share
                fl = int(share.to_integral_value(rounding=ROUND_DOWN))
                floors[k] = fl
                remainders[k] = share - Decimal(fl)

            deficit = remaining_target - sum(floors.values())
            order = sorted(
                active_keys,
                key=lambda k: (-remainders[k], -active_weights[k], k),
            )
            for k in order:
                if deficit <= 0:
                    break
                if floors[k] < caps[k]:
                    floors[k] += 1
                    deficit -= 1

            for k in active_keys:
                locked[k] = floors[k]
            remaining_target = deficit
            break

        allocated = {k: locked.get(k, 0) for k in keys}
        items = [
            BenchQuotaItem(
                group_key=k,
                weight=float(group_weights[k]),
                capacity_cap=caps[k],
                allocated_flasks=allocated[k],
                exact_share=f"{exact_shares[k]:.6f}",
                remainder=f"{remainders[k]:.6f}",
            )
            for k in keys
        ]
        return allocated, items

    def allocate_dispatch_pool(
        self,
        requested_total: int,
        bench_weights: dict[str, float],
        candidates: Iterable[LotPickCandidate],
        bench_caps_override: dict[str, int] | None = None,
    ) -> QuotaAllocationResult:
        """Allocate integer flasks across bench zones and distribute them to ranked lots."""
        cand_list = list(candidates)
        if requested_total <= 0:
            return QuotaAllocationResult(
                requested_total=requested_total,
                effective_target=0,
                allocated_total=0,
                conservation_drift=0,
                bench_allocations=(),
                lot_picks=(),
                status_code="ZERO_REQUESTED_QUOTA",
            )
        if not cand_list:
            return QuotaAllocationResult(
                requested_total=requested_total,
                effective_target=0,
                allocated_total=0,
                conservation_drift=0,
                bench_allocations=(),
                lot_picks=(),
                status_code="NO_DISPATCHABLE_LOTS",
            )

        by_bench: dict[str, list[LotPickCandidate]] = {}
        for cand in cand_list:
            if cand.available_flasks > 0:
                by_bench.setdefault(cand.bench_zone, []).append(cand)

        if not by_bench:
            return QuotaAllocationResult(
                requested_total=requested_total,
                effective_target=0,
                allocated_total=0,
                conservation_drift=0,
                bench_allocations=(),
                lot_picks=(),
                status_code="ZERO_AVAILABLE_INVENTORY",
            )

        effective_weights: dict[str, float] = {}
        effective_caps: dict[str, int] = {}
        for bench, bench_cands in sorted(by_bench.items()):
            stock_sum = sum(c.available_flasks for c in bench_cands)
            cap = stock_sum
            if bench_caps_override and bench in bench_caps_override:
                cap = min(stock_sum, max(0, int(bench_caps_override[bench])))
            effective_caps[bench] = cap
            effective_weights[bench] = float(bench_weights.get(bench, 1.0))

        bench_alloc, bench_items = self.allocate_integer_quotas(
            total_quota=requested_total,
            group_weights=effective_weights,
            group_caps=effective_caps,
        )

        lot_picks: list[LotPickPlan] = []
        for bench in sorted(by_bench.keys()):
            bench_target = bench_alloc.get(bench, 0)
            if bench_target <= 0:
                continue
            bench_cands = sorted(by_bench[bench], key=lambda c: (-c.calibrated_score, c.lot_id))
            lot_weights = {c.lot_id: max(0.01, c.calibrated_score) for c in bench_cands}
            lot_caps = {c.lot_id: c.available_flasks for c in bench_cands}
            lot_alloc, _ = self.allocate_integer_quotas(
                total_quota=bench_target,
                group_weights=lot_weights,
                group_caps=lot_caps,
            )
            for cand in bench_cands:
                picked = lot_alloc.get(cand.lot_id, 0)
                if picked > 0:
                    lot_picks.append(
                        LotPickPlan(
                            lot_id=cand.lot_id,
                            bench_zone=cand.bench_zone,
                            cultivar=cand.cultivar,
                            picked_flasks=picked,
                            available_flasks=cand.available_flasks,
                            calibrated_score=cand.calibrated_score,
                        )
                    )

        effective_target = min(requested_total, sum(effective_caps.values()))
        allocated_total = sum(p.picked_flasks for p in lot_picks)
        drift = effective_target - allocated_total
        status = "OK" if allocated_total == requested_total else "PARTIAL_CAPACITY_CONSERVED"
        return QuotaAllocationResult(
            requested_total=requested_total,
            effective_target=effective_target,
            allocated_total=allocated_total,
            conservation_drift=drift,
            bench_allocations=tuple(bench_items),
            lot_picks=tuple(lot_picks),
            status_code=status,
        )
