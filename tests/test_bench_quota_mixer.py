"""Unit tests for bench_quota_mixer Largest Remainder integer conservation."""

from __future__ import annotations

import unittest

from orchid_flask_recall.bench_quota_mixer import BenchQuotaMixerService, LotPickCandidate


class TestBenchQuotaMixer(unittest.TestCase):
    def setUp(self) -> None:
        self.mixer = BenchQuotaMixerService()

    def test_largest_remainder_conserves_exact_integer_sum(self) -> None:
        weights = {"BENCH_A": 0.45, "BENCH_B": 0.35, "BENCH_C": 0.20}
        for total in (1, 7, 13, 37, 100, 127):
            alloc, items = self.mixer.allocate_integer_quotas(total, weights)
            self.assertEqual(sum(alloc.values()), total)
            self.assertEqual(sum(item.allocated_flasks for item in items), total)

    def test_tie_breaking_gives_extra_unit_to_largest_fractional_remainder(self) -> None:
        # 10 split across 3 equal weights -> 3.333... each -> 1 remainder unit goes deterministically to first key
        weights = {"BENCH_A": 1.0, "BENCH_B": 1.0, "BENCH_C": 1.0}
        alloc, _ = self.mixer.allocate_integer_quotas(10, weights)
        self.assertEqual(sum(alloc.values()), 10)
        self.assertEqual(sorted(alloc.values()), [3, 3, 4])

    def test_capacity_cap_overflow_redistributes_without_losing_flasks(self) -> None:
        weights = {"BENCH_A": 0.70, "BENCH_B": 0.20, "BENCH_C": 0.10}
        caps = {"BENCH_A": 30, "BENCH_B": 50, "BENCH_C": 50}
        alloc, _ = self.mixer.allocate_integer_quotas(100, weights, caps)

        self.assertEqual(alloc["BENCH_A"], 30)
        self.assertEqual(sum(alloc.values()), 100)
        self.assertLessEqual(alloc["BENCH_B"], caps["BENCH_B"])
        self.assertLessEqual(alloc["BENCH_C"], caps["BENCH_C"])

    def test_total_demand_exceeding_total_capacity_saturates_all_caps(self) -> None:
        weights = {"BENCH_A": 0.5, "BENCH_B": 0.5}
        caps = {"BENCH_A": 12, "BENCH_B": 18}
        alloc, _ = self.mixer.allocate_integer_quotas(80, weights, caps)
        self.assertEqual(alloc, {"BENCH_A": 12, "BENCH_B": 18})

    def test_allocate_dispatch_pool_produces_lot_picks_with_zero_drift(self) -> None:
        candidates = [
            LotPickCandidate("L1", "BENCH_A_WARM", "V3", available_flasks=42, calibrated_score=0.55),
            LotPickCandidate("L2", "BENCH_A_WARM", "大辣椒", available_flasks=36, calibrated_score=0.45),
            LotPickCandidate("L3", "BENCH_B_ACCLIM", "黄金甲", available_flasks=28, calibrated_score=0.60),
            LotPickCandidate("L4", "BENCH_C_ALPINE", "雪山", available_flasks=26, calibrated_score=0.50),
        ]
        plan = self.mixer.allocate_dispatch_pool(
            requested_total=75,
            bench_weights={"BENCH_A_WARM": 0.45, "BENCH_B_ACCLIM": 0.35, "BENCH_C_ALPINE": 0.20},
            candidates=candidates,
        )
        self.assertEqual(plan.allocated_total, 75)
        self.assertEqual(plan.conservation_drift, 0)
        self.assertEqual(plan.status_code, "OK")
        for pick in plan.lot_picks:
            self.assertLessEqual(pick.picked_flasks, pick.available_flasks)

    def test_zero_demand_or_empty_candidates_handled_cleanly(self) -> None:
        empty_plan = self.mixer.allocate_dispatch_pool(
            requested_total=20,
            bench_weights={"BENCH_A": 1.0},
            candidates=[],
        )
        self.assertEqual(empty_plan.status_code, "NO_DISPATCHABLE_LOTS")
        self.assertEqual(empty_plan.allocated_total, 0)

        zero_plan = self.mixer.allocate_dispatch_pool(
            requested_total=0,
            bench_weights={"BENCH_A": 1.0},
            candidates=[LotPickCandidate("L1", "BENCH_A", "V3", 10, 0.5)],
        )
        self.assertEqual(zero_plan.status_code, "ZERO_REQUESTED_QUOTA")
        self.assertEqual(zero_plan.allocated_total, 0)


if __name__ == "__main__":
    unittest.main()
