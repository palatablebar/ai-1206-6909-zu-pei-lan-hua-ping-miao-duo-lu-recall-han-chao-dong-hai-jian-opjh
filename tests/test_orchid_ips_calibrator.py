"""Unit tests for orchid_ips_calibrator IPS debiasing, shifted LogSumExp, and OOD gate."""

from __future__ import annotations

import decimal
import math
import unittest

from orchid_flask_recall.orchid_ips_calibrator import (
    CalibrationConfig,
    IpsCandidateInput,
    OrchidIpsCalibratorService,
    compute_ece,
    helmholtz_free_energy,
    stable_logsumexp,
    stable_softmax,
)


class TestOrchidIpsCalibrator(unittest.TestCase):
    def setUp(self) -> None:
        self.service = OrchidIpsCalibratorService(CalibrationConfig(), config_hash="cal-v1")

    def test_shifted_logsumexp_and_softmax_match_decimal_reference_on_extreme_logits(self) -> None:
        logits = [500.0, 498.5, 495.0, -500.0]
        lse_val = stable_logsumexp(logits)
        probs = stable_softmax(logits, temperature=1.0)

        with decimal.localcontext() as ctx:
            ctx.prec = 60
            m = max(decimal.Decimal(str(x)) for x in logits)
            shifted_sum = sum((decimal.Decimal(str(x)) - m).exp() for x in logits)
            ref_lse = float(m + shifted_sum.ln())

        self.assertFalse(math.isnan(lse_val) or math.isinf(lse_val))
        self.assertLess(abs(lse_val - ref_lse), 1e-6)
        self.assertAlmostEqual(sum(probs), 1.0, places=8)
        self.assertTrue(all(0.0 <= p <= 1.0 and not math.isnan(p) for p in probs))

    def test_helmholtz_free_energy_rejects_flat_ood_logits(self) -> None:
        ood_inputs = [
            IpsCandidateInput(lot_id="L1", fused_score=0.005, exposure_pos=1, historical_cvr=0.1, bm25_raw=0.0),
            IpsCandidateInput(lot_id="L2", fused_score=0.004, exposure_pos=2, historical_cvr=0.1, bm25_raw=0.0),
            IpsCandidateInput(lot_id="L3", fused_score=0.003, exposure_pos=3, historical_cvr=0.1, bm25_raw=0.0),
        ]
        res = self.service.calibrate_and_score(ood_inputs)

        self.assertTrue(res.is_ood)
        self.assertEqual(res.rejection_reason, "OOD_HIGH_FREE_ENERGY")
        self.assertGreater(res.free_energy, res.ood_threshold)

    def test_strong_in_domain_logits_pass_ood_gate(self) -> None:
        in_domain = [
            IpsCandidateInput(lot_id="L1", fused_score=0.045, exposure_pos=1, historical_cvr=0.45, bm25_raw=14.0),
            IpsCandidateInput(lot_id="L2", fused_score=0.032, exposure_pos=5, historical_cvr=0.50, bm25_raw=8.0),
            IpsCandidateInput(lot_id="L3", fused_score=0.020, exposure_pos=9, historical_cvr=0.35, bm25_raw=3.0),
        ]
        res = self.service.calibrate_and_score(in_domain)

        self.assertFalse(res.is_ood)
        self.assertIsNone(res.rejection_reason)
        self.assertLess(res.free_energy, res.ood_threshold)
        self.assertAlmostEqual(sum(c.calibrated_prob for c in res.candidates), 1.0, places=6)

    def test_ips_debiasing_lifts_high_cvr_tail_item_over_equal_fused_head_item(self) -> None:
        head = IpsCandidateInput(lot_id="HEAD", fused_score=0.035, exposure_pos=1, historical_cvr=0.30, bm25_raw=8.0)
        tail = IpsCandidateInput(lot_id="TAIL", fused_score=0.035, exposure_pos=8, historical_cvr=0.48, bm25_raw=8.0)

        res = self.service.calibrate_and_score([head, tail])
        self.assertEqual(res.candidates[0].lot_id, "TAIL")
        self.assertGreater(res.candidates[0].ips_weight, res.candidates[1].ips_weight)

    def test_temperature_scaling_reduces_ece_on_overconfident_logits(self) -> None:
        samples = [
            ([3.5, 0.2], 1),
            ([3.2, 0.4], 0),
            ([2.8, 0.3], 1),
            ([2.9, 0.5], 0),
            ([3.1, 0.1], 1),
            ([3.0, 0.4], 0),
        ]
        uncal_probs = [stable_softmax(logits, temperature=0.5)[0] for logits, _ in samples]
        cal_probs = [stable_softmax(logits, temperature=4.5)[0] for logits, _ in samples]
        labels = [lbl for _, lbl in samples]

        ece_uncal = compute_ece(uncal_probs, labels, num_bins=5)
        ece_cal = compute_ece(cal_probs, labels, num_bins=5)
        self.assertLess(ece_cal, ece_uncal)

    def test_cache_invalidation_clears_calibrated_entries_on_config_hash_change(self) -> None:
        items = [IpsCandidateInput(lot_id="L1", fused_score=0.04, exposure_pos=1, historical_cvr=0.4, bm25_raw=10.0)]
        r1 = self.service.calibrate_and_score(items)
        r2 = self.service.calibrate_and_score(items)
        self.assertFalse(r1.from_cache)
        self.assertTrue(r2.from_cache)

        self.service.invalidate_cache("cal-v2")
        r3 = self.service.calibrate_and_score(items)
        self.assertFalse(r3.from_cache)
        self.assertEqual(r3.config_hash, "cal-v2")
        self.assertEqual(self.service.invalidation_count, 1)
        self.assertLess(helmholtz_free_energy([5.0, 2.0], temperature=1.0), 0.0)


if __name__ == "__main__":
    unittest.main()
