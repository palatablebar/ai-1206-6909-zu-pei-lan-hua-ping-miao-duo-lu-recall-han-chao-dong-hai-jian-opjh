"""Unit tests for flask_recall_eval Recall@K, NDCG@K, interception metrics, and zero-safe guards."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from orchid_flask_recall.flask_recall_eval import (
    FlaskRecallEvalService,
    InterceptionCase,
    QueryEvalCase,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestFlaskRecallEval(unittest.TestCase):
    def setUp(self) -> None:
        self.eval_svc = FlaskRecallEvalService()

    def test_perfect_ranking_yields_unit_recall_ndcg_and_mrr(self) -> None:
        case = QueryEvalCase(
            query_id="E1",
            predicted_ids=("L1", "L2", "L3"),
            relevance_grades={"L1": 3.0, "L2": 2.0, "L3": 1.0},
        )
        m = self.eval_svc.evaluate_query(case, k=3)
        self.assertEqual(m.status_code, "OK")
        self.assertAlmostEqual(m.recall_at_k, 1.0, places=6)
        self.assertAlmostEqual(m.ndcg_at_k, 1.0, places=6)
        self.assertAlmostEqual(m.mrr_at_k, 1.0, places=6)

    def test_empty_relevant_set_avoids_zero_division_and_flags_status(self) -> None:
        case = QueryEvalCase(
            query_id="E2",
            predicted_ids=("L1", "L2"),
            relevance_grades={},
        )
        m = self.eval_svc.evaluate_query(case, k=5)
        self.assertEqual(m.status_code, "EMPTY_RELEVANT_SET")
        self.assertEqual(m.ndcg_at_k, 0.0)
        self.assertEqual(m.recall_at_k, 0.0)
        self.assertEqual(m.mrr_at_k, 0.0)

    def test_empty_predictions_returns_zero_without_exception(self) -> None:
        case = QueryEvalCase(
            query_id="E3",
            predicted_ids=(),
            relevance_grades={"L1": 2.0, "L2": 1.0},
        )
        m = self.eval_svc.evaluate_query(case, k=5)
        self.assertEqual(m.status_code, "EMPTY_PREDICTIONS")
        self.assertEqual(m.recall_at_k, 0.0)
        self.assertEqual(m.ndcg_at_k, 0.0)

    def test_all_negative_interception_bucket_reports_explicit_status_without_zero_div(self) -> None:
        cases = [
            InterceptionCase("L1", predicted_blocked=False, actual_blocked=False),
            InterceptionCase("L2", predicted_blocked=False, actual_blocked=False),
            InterceptionCase("L3", predicted_blocked=False, actual_blocked=False),
        ]
        res = self.eval_svc.evaluate_interception(cases)
        self.assertEqual(res.status_code, "ALL_NEGATIVE_BUCKET")
        self.assertEqual(res.precision, 0.0)
        self.assertEqual(res.recall, 0.0)
        self.assertEqual(res.f1, 0.0)
        self.assertAlmostEqual(res.accuracy, 1.0, places=6)

    def test_zero_total_interception_cases_returns_safe_zeros(self) -> None:
        res = self.eval_svc.evaluate_interception([])
        self.assertEqual(res.status_code, "ZERO_TOTAL_CASES")
        self.assertEqual(res.accuracy, 0.0)
        self.assertEqual(res.f1, 0.0)

    def test_batch_eval_over_mixed_sample_data_separates_valid_and_empty_queries(self) -> None:
        doc = json.loads((REPO_ROOT / "sample_data" / "eval_benchmark_mixed.json").read_text(encoding="utf-8"))
        queries = [QueryEvalCase.from_dict(q) for q in doc["queries"]]
        ic_cases = [InterceptionCase.from_dict(c) for c in doc["interception_cases"]]

        summary = self.eval_svc.evaluate_batch(queries, interception_cases=ic_cases, k=doc["k"])
        self.assertEqual(summary.total_queries, 3)
        self.assertEqual(summary.valid_queries, 2)
        self.assertEqual(summary.empty_relevant_queries, 1)
        self.assertEqual(summary.empty_prediction_queries, 1)
        self.assertIsNotNone(summary.interception)
        assert summary.interception is not None
        self.assertAlmostEqual(summary.interception.f1, 1.0, places=6)


if __name__ == "__main__":
    unittest.main()
