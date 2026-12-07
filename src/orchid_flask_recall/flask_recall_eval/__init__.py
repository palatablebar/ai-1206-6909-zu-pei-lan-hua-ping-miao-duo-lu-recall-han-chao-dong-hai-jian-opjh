"""Public facade for offline multi-channel recall and interception evaluation."""

from .contracts import (
    BatchEvalSummary,
    InterceptionCase,
    InterceptionMetrics,
    QueryEvalCase,
    QueryEvalMetrics,
)
from .service import FlaskRecallEvalService

__all__ = [
    "BatchEvalSummary",
    "FlaskRecallEvalService",
    "InterceptionCase",
    "InterceptionMetrics",
    "QueryEvalCase",
    "QueryEvalMetrics",
]
