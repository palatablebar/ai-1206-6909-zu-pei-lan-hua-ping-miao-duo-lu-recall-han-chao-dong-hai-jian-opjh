"""Unit tests for nursery_multi_recall three-channel retrieval and scale-invariant fusion."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from orchid_flask_recall.flask_query_intake import FlaskQueryIntakeService, FlaskQueryRequest
from orchid_flask_recall.nursery_multi_recall import (
    ChannelFusionWeights,
    FlaskLotRecord,
    NurseryMultiRecallService,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestNurseryMultiRecall(unittest.TestCase):
    def setUp(self) -> None:
        catalog = json.loads((REPO_ROOT / "configs" / "orchid_catalog.json").read_text(encoding="utf-8"))
        self.lots = [FlaskLotRecord.from_dict(item) for item in catalog["lots"]]
        self.intake = FlaskQueryIntakeService()
        self.recall = NurseryMultiRecallService(self.lots)

    def test_bm25_surfaces_exact_cultivar_and_medium_lot(self) -> None:
        q = self.intake.normalize(FlaskQueryRequest(query_id="R1", raw_text="V3 白花 蝴蝶兰 1/2MS"))
        res = self.recall.recall(q, top_k=5)

        self.assertEqual(res.status_code, "OK")
        self.assertEqual(res.candidates[0].lot.lot_id, "LOT-PHAL-V3-F3-01")
        self.assertGreater(res.candidates[0].bm25_raw, 0.0)

    def test_rrf_fusion_is_invariant_to_arbitrary_channel_scaling(self) -> None:
        bm25 = {"L1": 18.0, "L2": 12.0, "L3": 7.5, "L4": 2.0}
        thermo = {"L1": 0.72, "L2": 0.94, "L3": 0.88, "L4": 0.96}
        shelf = {"L1": 0.40, "L2": 0.85, "L3": 0.92, "L4": 0.55}

        weights = ChannelFusionWeights(bm25=0.45, thermo_light=0.30, shelf_affinity=0.25, rrf_k=60, fusion_mode="rrf")
        fused_base, _, _, _ = NurseryMultiRecallService.fuse_channels(bm25, thermo, shelf, weights)

        bm25_scaled = {k: v * 1000.0 for k, v in bm25.items()}
        thermo_scaled = {k: v * 500.0 for k, v in thermo.items()}
        fused_scaled, _, _, _ = NurseryMultiRecallService.fuse_channels(bm25_scaled, thermo_scaled, shelf, weights)

        order_base = sorted(fused_base, key=lambda x: (-fused_base[x], x))
        order_scaled = sorted(fused_scaled, key=lambda x: (-fused_scaled[x], x))
        self.assertEqual(order_base, order_scaled)
        for lid in fused_base:
            self.assertAlmostEqual(fused_base[lid], fused_scaled[lid], places=10)

    def test_quantile_fusion_is_invariant_to_channel_scaling(self) -> None:
        bm25 = {"A": 25.0, "B": 15.0, "C": 5.0}
        thermo = {"A": 0.5, "B": 0.9, "C": 0.95}
        shelf = {"A": 0.6, "B": 0.8, "C": 0.7}

        weights = ChannelFusionWeights(bm25=0.4, thermo_light=0.35, shelf_affinity=0.25, fusion_mode="quantile")
        fused_1, _, _, _ = NurseryMultiRecallService.fuse_channels(bm25, thermo, shelf, weights)
        fused_2, _, _, _ = NurseryMultiRecallService.fuse_channels(
            bm25,
            {k: v * 10000.0 for k, v in thermo.items()},
            {k: v * 0.01 for k, v in shelf.items()},
            weights,
        )
        self.assertEqual(
            sorted(fused_1, key=lambda x: (-fused_1[x], x)),
            sorted(fused_2, key=lambda x: (-fused_2[x], x)),
        )

    def test_thermo_light_vector_favors_alpine_cymbidium_at_cool_targets(self) -> None:
        q = self.intake.normalize(
            FlaskQueryRequest(
                query_id="R4",
                raw_text="雪山 大花蕙兰",
                target_temp_c=18.0,
                target_lux_klux=3.3,
                target_humidity_rh=65.0,
            )
        )
        thermo = self.recall.compute_thermo_light_scores(q)
        self.assertGreater(thermo["LOT-CYMB-SNOW-F3-06"], thermo["LOT-PHAL-PURPLE-F1-12"])

    def test_shelf_affinity_penalizes_near_expiry_and_boosts_co_cultivars(self) -> None:
        q = self.intake.normalize(
            FlaskQueryRequest(query_id="R5", raw_text="黄金甲 黄花 蝴蝶兰", target_shelf_days=14)
        )
        bm25 = self.recall.compute_bm25_scores(q.tokens)
        shelf = self.recall.compute_shelf_affinity_scores(q, bm25)
        self.assertGreater(shelf["LOT-PHAL-V3-F3-01"], shelf["LOT-CATT-GOLD-F2-10"])

    def test_empty_catalog_and_unmatched_query_return_explicit_status(self) -> None:
        empty_svc = NurseryMultiRecallService([])
        q = self.intake.normalize(FlaskQueryRequest(query_id="R6", raw_text="蝴蝶兰"))
        empty_res = empty_svc.recall(q)
        self.assertEqual(empty_res.status_code, "EMPTY_CATALOG")
        self.assertEqual(len(empty_res.candidates), 0)

        noise_q = self.intake.normalize(FlaskQueryRequest(query_id="R7", raw_text="不锈钢保温杯"))
        noise_res = self.recall.recall(noise_q, top_k=4)
        self.assertEqual(noise_res.status_code, "NO_LEXICAL_MATCH_FALLBACK")


if __name__ == "__main__":
    unittest.main()
