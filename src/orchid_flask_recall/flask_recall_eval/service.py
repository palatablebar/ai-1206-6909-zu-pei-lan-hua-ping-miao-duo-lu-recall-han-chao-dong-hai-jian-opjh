"""Offline retrieval and interception evaluation with empty-set and zero-division guards."""

from __future__ import annotations

import math
from typing import Iterable

from .contracts import (
    BatchEvalSummary,
    InterceptionCase,
    InterceptionMetrics,
    QueryEvalCase,
    QueryEvalMetrics,
)


class FlaskRecallEvalService:
    """Computes Recall@K, NDCG@K, MRR@K, and gate interception metrics safely."""

    @staticmethod
    def _dedup_top_k(predicted_ids: Iterable[str], k: int) -> list[str]:
        if k <= 0:
            return []
        seen: set[str] = set()
        result: list[str] = []
        for item in predicted_ids:
            if item in seen:
                continue
            seen.add(item)
            result.append(item)
            if len(result) >= k:
                break
        return result

    def evaluate_query(self, case: QueryEvalCase, k: int = 5) -> QueryEvalMetrics:
        """Evaluate Recall@K, NDCG@K, and MRR@K for one query without zero-division errors."""
        positive_grades = {lid: rel for lid, rel in case.relevance_grades.items() if rel > 0.0}
        if not positive_grades:
            return QueryEvalMetrics(
                query_id=case.query_id,
                k=k,
                recall_at_k=0.0,
                ndcg_at_k=0.0,
                mrr_at_k=0.0,
                relevant_count=0,
                hit_count=0,
                status_code="EMPTY_RELEVANT_SET",
            )

        top_preds = self._dedup_top_k(case.predicted_ids, k)
        if not top_preds:
            return QueryEvalMetrics(
                query_id=case.query_id,
                k=k,
                recall_at_k=0.0,
                ndcg_at_k=0.0,
                mrr_at_k=0.0,
                relevant_count=len(positive_grades),
                hit_count=0,
                status_code="EMPTY_PREDICTIONS",
            )

        hits = 0
        dcg = 0.0
        mrr = 0.0
        for rank_idx, lid in enumerate(top_preds, start=1):
            rel = positive_grades.get(lid, 0.0)
            if rel > 0.0:
                hits += 1
                if mrr == 0.0:
                    mrr = 1.0 / rank_idx
                dcg += (2.0 ** rel - 1.0) / math.log2(rank_idx + 1)

        ideal_rels = sorted(positive_grades.values(), reverse=True)[: max(1, k)]
        idcg = sum((2.0 ** rel - 1.0) / math.log2(idx + 1) for idx, rel in enumerate(ideal_rels, start=1))

        recall_k = hits / len(positive_grades)
        ndcg_k = (dcg / idcg) if idcg > 0.0 else 0.0

        return QueryEvalMetrics(
            query_id=case.query_id,
            k=k,
            recall_at_k=recall_k,
            ndcg_at_k=ndcg_k,
            mrr_at_k=mrr,
            relevant_count=len(positive_grades),
            hit_count=hits,
            status_code="OK",
        )

    def evaluate_interception(self, cases: Iterable[InterceptionCase]) -> InterceptionMetrics:
        """Compute interception accuracy, precision, recall, and F1 safely on degenerate buckets."""
        case_list = list(cases)
        total = len(case_list)
        if total == 0:
            return InterceptionMetrics(
                total_cases=0,
                true_positives=0,
                false_positives=0,
                true_negatives=0,
                false_negatives=0,
                accuracy=0.0,
                precision=0.0,
                recall=0.0,
                f1=0.0,
                status_code="ZERO_TOTAL_CASES",
            )

        tp = sum(1 for c in case_list if c.predicted_blocked and c.actual_blocked)
        fp = sum(1 for c in case_list if c.predicted_blocked and not c.actual_blocked)
        tn = sum(1 for c in case_list if not c.predicted_blocked and not c.actual_blocked)
        fn = sum(1 for c in case_list if not c.predicted_blocked and c.actual_blocked)

        accuracy = (tp + tn) / total
        actual_positives = tp + fn
        predicted_positives = tp + fp

        precision = (tp / predicted_positives) if predicted_positives > 0 else 0.0
        recall = (tp / actual_positives) if actual_positives > 0 else 0.0
        f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0.0 else 0.0

        if actual_positives == 0:
            status = "ALL_NEGATIVE_BUCKET"
        elif predicted_positives == 0:
            status = "ZERO_PREDICTED_POSITIVES"
        else:
            status = "OK"

        return InterceptionMetrics(
            total_cases=total,
            true_positives=tp,
            false_positives=fp,
            true_negatives=tn,
            false_negatives=fn,
            accuracy=accuracy,
            precision=precision,
            recall=recall,
            f1=f1,
            status_code=status,
        )

    def evaluate_batch(
        self,
        queries: Iterable[QueryEvalCase],
        interception_cases: Iterable[InterceptionCase] = (),
        k: int = 5,
    ) -> BatchEvalSummary:
        """Aggregate query retrieval and gate interception metrics over an offline benchmark."""
        per_query = [self.evaluate_query(q, k=k) for q in queries]
        valid = [q for q in per_query if q.status_code != "EMPTY_RELEVANT_SET"]
        empty_rel = sum(1 for q in per_query if q.status_code == "EMPTY_RELEVANT_SET")
        empty_pred = sum(1 for q in per_query if q.status_code == "EMPTY_PREDICTIONS")

        if valid:
            mean_recall = sum(q.recall_at_k for q in valid) / len(valid)
            mean_ndcg = sum(q.ndcg_at_k for q in valid) / len(valid)
            mean_mrr = sum(q.mrr_at_k for q in valid) / len(valid)
        else:
            mean_recall = 0.0
            mean_ndcg = 0.0
            mean_mrr = 0.0

        ic_list = list(interception_cases)
        ic_metrics = self.evaluate_interception(ic_list) if ic_list else None

        return BatchEvalSummary(
            k=k,
            total_queries=len(per_query),
            valid_queries=len(valid),
            empty_relevant_queries=empty_rel,
            empty_prediction_queries=empty_pred,
            mean_recall_at_k=mean_recall,
            mean_ndcg_at_k=mean_ndcg,
            mean_mrr_at_k=mean_mrr,
            per_query=tuple(per_query),
            interception=ic_metrics,
        )
