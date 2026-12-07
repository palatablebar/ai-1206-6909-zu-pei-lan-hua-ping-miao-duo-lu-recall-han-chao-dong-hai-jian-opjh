"""Unit tests for frost_quarantine_gate priority arbitration and UTC windows."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from orchid_flask_recall.frost_quarantine_gate import (
    FrostQuarantineGateService,
    GateCheckInput,
    QuarantineFrostRule,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestFrostQuarantineGate(unittest.TestCase):
    def setUp(self) -> None:
        policy = json.loads((REPO_ROOT / "configs" / "nursery_policy.json").read_text(encoding="utf-8"))
        self.rules = [QuarantineFrostRule.from_dict(r) for r in policy["quarantine_and_frost_rules"]]

    def test_quarantine_embargo_overrides_frost_and_baseline_regardless_of_rule_order(self) -> None:
        gate_forward = FrostQuarantineGateService(self.rules, config_hash="h-fwd")
        gate_reversed = FrostQuarantineGateService(list(reversed(self.rules)), config_hash="h-rev")

        candidate = GateCheckInput(
            lot_id="LOT-PHAL-ERWIN-F3-03",
            genus="Phalaenopsis",
            origin_region="QUAR_ZONE_GD_SOUTH",
            destination_region="NORTH_COLD",
            forecast_temp_c=1.0,
            shelf_days_left=24,
            lot_min_safe_temp_c=10.5,
            heated_pack=True,
            check_time_utc="2026-12-05T12:00:00Z",
        )
        dec_fwd = gate_forward.arbitrate(candidate)
        dec_rev = gate_reversed.arbitrate(candidate)

        self.assertEqual(dec_fwd.verdict, "BLOCK_QUARANTINE")
        self.assertEqual(dec_fwd.winning_category, "QUARANTINE_EMBARGO")
        self.assertFalse(dec_fwd.is_dispatchable)
        self.assertEqual(dec_fwd.verdict, dec_rev.verdict)
        self.assertEqual(dec_fwd.winning_rule_id, dec_rev.winning_rule_id)
        self.assertTrue(len(dec_fwd.overridden_rules) >= 1)

    def test_frost_lockdown_mitigated_only_above_hard_freeze_with_heated_pack(self) -> None:
        gate = FrostQuarantineGateService(self.rules, config_hash="h1")

        # 5.0C in NORTH_COLD with heated_pack -> ALLOW_INSULATED
        mild_cold = GateCheckInput(
            lot_id="LOT-PHAL-V3-F3-01",
            genus="Phalaenopsis",
            origin_region="SOUTH_WARM",
            destination_region="NORTH_COLD",
            forecast_temp_c=5.0,
            shelf_days_left=28,
            lot_min_safe_temp_c=11.0,
            heated_pack=True,
            check_time_utc="2026-12-05T12:00:00Z",
        )
        dec_mild = gate.arbitrate(mild_cold)
        self.assertEqual(dec_mild.verdict, "ALLOW_INSULATED")
        self.assertTrue(dec_mild.is_dispatchable)

        # 1.0C below hard freeze floor 2.0C even with heated_pack -> HOLD_FROST
        severe_cold = GateCheckInput(
            lot_id="LOT-PHAL-V3-F3-01",
            genus="Phalaenopsis",
            origin_region="SOUTH_WARM",
            destination_region="NORTH_COLD",
            forecast_temp_c=1.0,
            shelf_days_left=28,
            lot_min_safe_temp_c=11.0,
            heated_pack=True,
            check_time_utc="2026-12-05T12:00:00Z",
        )
        dec_severe = gate.arbitrate(severe_cold)
        self.assertEqual(dec_severe.verdict, "HOLD_FROST")
        self.assertFalse(dec_severe.is_dispatchable)

    def test_expiry_guard_holds_near_senescent_flasks(self) -> None:
        gate = FrostQuarantineGateService(self.rules, config_hash="h1")
        cand = GateCheckInput(
            lot_id="LOT-CATT-GOLD-F2-10",
            genus="Cattleya",
            origin_region="SOUTH_WARM",
            destination_region="EAST_COAST",
            forecast_temp_c=18.0,
            shelf_days_left=6,
            lot_min_safe_temp_c=8.0,
            heated_pack=False,
            check_time_utc="2026-12-05T12:00:00Z",
        )
        dec = gate.arbitrate(cand)
        self.assertEqual(dec.verdict, "HOLD_SHELF")
        self.assertEqual(dec.winning_category, "EXPIRY_GUARD")
        self.assertFalse(dec.is_dispatchable)

    def test_half_open_utc_window_boundary_semantics(self) -> None:
        seasonal_rule = QuarantineFrostRule(
            rule_id="RULE_SHORT_WINDOW",
            category="QUARANTINE_EMBARGO",
            priority=100,
            region_pattern="EAST_COAST",
            genus_pattern="*",
            min_safe_temp_c=4.0,
            hard_freeze_floor_c=-2.0,
            min_shelf_days=7,
            allow_heated_pack=False,
            effective_from="2026-12-10T00:00:00Z",
            effective_until="2026-12-15T00:00:00Z",
            reason="5-day temporary embargo",
        )
        gate = FrostQuarantineGateService([seasonal_rule], config_hash="win1")

        at_start = GateCheckInput(
            lot_id="L-WIN",
            genus="Cymbidium",
            origin_region="EAST_COAST",
            destination_region="SOUTH_WARM",
            forecast_temp_c=18.0,
            shelf_days_left=20,
            check_time_utc="2026-12-10T00:00:00Z",
        )
        at_end = GateCheckInput(
            lot_id="L-WIN",
            genus="Cymbidium",
            origin_region="EAST_COAST",
            destination_region="SOUTH_WARM",
            forecast_temp_c=18.0,
            shelf_days_left=20,
            check_time_utc="2026-12-15T00:00:00Z",
        )
        self.assertEqual(gate.arbitrate(at_start).verdict, "BLOCK_QUARANTINE")
        self.assertEqual(gate.arbitrate(at_end).verdict, "RELEASE")

    def test_cache_hit_and_config_hash_invalidation(self) -> None:
        gate = FrostQuarantineGateService(self.rules, config_hash="h-init")
        cand = GateCheckInput(
            lot_id="LOT-DEND-NOB-F3-08",
            genus="Dendrobium",
            origin_region="EAST_COAST",
            destination_region="SOUTH_WARM",
            forecast_temp_c=18.0,
            shelf_days_left=29,
            lot_min_safe_temp_c=5.0,
        )
        d1 = gate.arbitrate(cand)
        d2 = gate.arbitrate(cand)
        self.assertFalse(d1.from_cache)
        self.assertTrue(d2.from_cache)

        gate.invalidate_cache("h-next")
        d3 = gate.arbitrate(cand)
        self.assertFalse(d3.from_cache)
        self.assertEqual(d3.config_hash, "h-next")
        self.assertEqual(gate.invalidation_count, 1)

    def test_baseline_release_allows_healthy_warm_corridor_lot(self) -> None:
        gate = FrostQuarantineGateService(self.rules, config_hash="h1")
        cand = GateCheckInput(
            lot_id="LOT-PHAL-V3-F3-01",
            genus="Phalaenopsis",
            origin_region="SOUTH_WARM",
            destination_region="EAST_COAST",
            forecast_temp_c=19.0,
            shelf_days_left=28,
            lot_min_safe_temp_c=11.0,
            heated_pack=False,
        )
        dec = gate.arbitrate(cand)
        self.assertEqual(dec.verdict, "RELEASE")
        self.assertTrue(dec.is_dispatchable)


if __name__ == "__main__":
    unittest.main()
