"""Data contracts for offline retrieval and frost/quarantine interception evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class QueryEvalCase:
    """Single query prediction list and graded ground-truth relevance."""

    query_id: str
    predicted_ids: tuple[str, ...]
    relevance_grades: dict[str, float]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QueryEvalCase:
        return cls(
            query_id=str(data["query_id"]),
            predicted_ids=tuple(str(x) for x in data.get("predicted_ids", ())),
            relevance_grades={str(k): float(v) for k, v in (data.get("relevance_grades") or {}).items()},
        )


@dataclass(frozen=True)
class QueryEvalMetrics:
    """Per-query Recall@K, NDCG@K, MRR@K, and explicit empty-state status."""

    query_id: str
    k: int
    recall_at_k: float
    ndcg_at_k: float
    mrr_at_k: float
    relevant_count: int
    hit_count: int
    status_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "k": self.k,
            "recall_at_k": round(self.recall_at_k, 6),
            "ndcg_at_k": round(self.ndcg_at_k, 6),
            "mrr_at_k": round(self.mrr_at_k, 6),
            "relevant_count": self.relevant_count,
            "hit_count": self.hit_count,
            "status_code": self.status_code,
        }


@dataclass(frozen=True)
class InterceptionCase:
    """Single frost/quarantine gate classification sample."""

    lot_id: str
    predicted_blocked: bool
    actual_blocked: bool

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> InterceptionCase:
        return cls(
            lot_id=str(data["lot_id"]),
            predicted_blocked=bool(data["predicted_blocked"]),
            actual_blocked=bool(data["actual_blocked"]),
        )


@dataclass(frozen=True)
class InterceptionMetrics:
    """Gate classification accuracy, precision, recall, F1, and zero-positive bucket flags."""

    total_cases: int
    true_positives: int
    false_positives: int
    true_negatives: int
    false_negatives: int
    accuracy: float
    precision: float
    recall: float
    f1: float
    status_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_cases": self.total_cases,
            "true_positives": self.true_positives,
            "false_positives": self.false_positives,
            "true_negatives": self.true_negatives,
            "false_negatives": self.false_negatives,
            "accuracy": round(self.accuracy, 6),
            "precision": round(self.precision, 6),
            "recall": round(self.recall, 6),
            "f1": round(self.f1, 6),
            "status_code": self.status_code,
        }


@dataclass(frozen=True)
class BatchEvalSummary:
    """Aggregated offline evaluation report covering retrieval and gate interception."""

    k: int
    total_queries: int
    valid_queries: int
    empty_relevant_queries: int
    empty_prediction_queries: int
    mean_recall_at_k: float
    mean_ndcg_at_k: float
    mean_mrr_at_k: float
    per_query: tuple[QueryEvalMetrics, ...] = field(default_factory=tuple)
    interception: InterceptionMetrics | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "k": self.k,
            "total_queries": self.total_queries,
            "valid_queries": self.valid_queries,
            "empty_relevant_queries": self.empty_relevant_queries,
            "empty_prediction_queries": self.empty_prediction_queries,
            "mean_recall_at_k": round(self.mean_recall_at_k, 6),
            "mean_ndcg_at_k": round(self.mean_ndcg_at_k, 6),
            "mean_mrr_at_k": round(self.mean_mrr_at_k, 6),
            "per_query": [q.to_dict() for q in self.per_query],
            "interception": self.interception.to_dict() if self.interception is not None else None,
        }
