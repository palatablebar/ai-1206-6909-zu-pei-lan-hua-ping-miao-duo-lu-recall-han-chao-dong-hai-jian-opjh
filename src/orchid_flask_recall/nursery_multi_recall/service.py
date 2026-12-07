"""Three-channel heterogeneous recall (BM25, thermo-light vector, shelf affinity) and RRF/quantile fusion."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Iterable, Sequence

from ..flask_query_intake.contracts import NormalizedFlaskQuery
from .contracts import (
    ChannelFusionWeights,
    FlaskLotRecord,
    RecallCandidate,
    RecallResult,
)

GEN_STAGE_NUM = {"F1": 1.0, "F2": 2.0, "F3": 3.0}
MEDIUM_OSMOLARITY = {
    "HYPONEX": 2.0,
    "VW": 2.1,
    "KC": 2.3,
    "1/2MS": 2.4,
    "MS": 2.8,
}
TOKEN_SPLIT_RE = re.compile(r"[A-Za-z0-9]+(?:/[A-Za-z0-9]+)*|[\u4e00-\u9fff]+")


def tokenize_lot_document(lot: FlaskLotRecord) -> list[str]:
    """Build lexical tokens including CJK bigrams and alphanumeric cultivar/medium codes."""
    combined = " ".join(
        [
            lot.cultivar,
            lot.genus,
            lot.color,
            lot.generation,
            lot.medium,
            lot.notes,
        ]
    )
    tokens: list[str] = []
    for match in TOKEN_SPLIT_RE.finditer(combined):
        raw_tok = match.group(0)
        if re.fullmatch(r"[A-Za-z0-9/]+", raw_tok):
            tokens.append(raw_tok.upper())
        else:
            tokens.append(raw_tok)
            if len(raw_tok) >= 2:
                for idx in range(len(raw_tok) - 1):
                    tokens.append(raw_tok[idx : idx + 2])
    return tokens


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute numerically safe cosine similarity in [-1.0, 1.0]."""
    if len(vec_a) != len(vec_b) or not vec_a:
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 1e-12 or norm_b <= 1e-12:
        return 0.0
    value = dot / (norm_a * norm_b)
    return max(-1.0, min(1.0, value))


class NurseryMultiRecallService:
    """Indexes orchid flask lots and executes scale-invariant multi-channel retrieval."""

    def __init__(
        self,
        lots: Iterable[FlaskLotRecord],
        weights: ChannelFusionWeights | None = None,
    ) -> None:
        self._lots: list[FlaskLotRecord] = sorted(lots, key=lambda item: item.lot_id)
        self._weights = weights or ChannelFusionWeights()
        self._doc_tokens: dict[str, Counter[str]] = {}
        self._doc_lengths: dict[str, int] = {}
        self._df: Counter[str] = Counter()
        self._avg_dl: float = 1.0
        self._build_bm25_index()

    @property
    def catalog_size(self) -> int:
        return len(self._lots)

    def _build_bm25_index(self) -> None:
        if not self._lots:
            return
        total_len = 0
        for lot in self._lots:
            toks = tokenize_lot_document(lot)
            tf = Counter(toks)
            self._doc_tokens[lot.lot_id] = tf
            self._doc_lengths[lot.lot_id] = len(toks)
            total_len += len(toks)
            for term in tf:
                self._df[term] += 1
        self._avg_dl = max(1.0, total_len / len(self._lots))

    def compute_bm25_scores(self, query_tokens: Sequence[str], k1: float = 1.5, b: float = 0.75) -> dict[str, float]:
        """Compute Okapi BM25 scores across all lots."""
        n_docs = len(self._lots)
        if n_docs == 0 or not query_tokens:
            return {lot.lot_id: 0.0 for lot in self._lots}

        unique_q = list(dict.fromkeys(tok.upper() if tok.isascii() else tok for tok in query_tokens))
        scores: dict[str, float] = {}
        for lot in self._lots:
            tf_map = self._doc_tokens[lot.lot_id]
            dl = self._doc_lengths[lot.lot_id]
            total = 0.0
            for term in unique_q:
                tf = tf_map.get(term, 0)
                if tf <= 0:
                    continue
                df = self._df.get(term, 0)
                idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
                denom = tf + k1 * (1.0 - b + b * (dl / self._avg_dl))
                total += idf * ((tf * (k1 + 1.0)) / max(denom, 1e-12))
            scores[lot.lot_id] = total
        return scores

    def compute_thermo_light_scores(self, query: NormalizedFlaskQuery) -> dict[str, float]:
        """Compute 6D thermo-photoperiod suitability cosine similarity per lot."""
        q_osm = MEDIUM_OSMOLARITY.get(query.medium, 2.4)
        q_gen = GEN_STAGE_NUM.get(query.generation, 3.0)
        q_vec = (
            query.target_temp_c / 30.0,
            max(0.0, query.forecast_temp_c) / 25.0,
            query.target_lux_klux / 5.0,
            query.target_humidity_rh / 100.0,
            q_osm / 5.0,
            q_gen / 3.0,
        )
        scores: dict[str, float] = {}
        for lot in self._lots:
            l_gen = GEN_STAGE_NUM.get(lot.generation, 3.0)
            l_vec = (
                lot.opt_temp_c / 30.0,
                max(0.0, lot.min_safe_temp_c) / 25.0,
                lot.lux_klux / 5.0,
                lot.humidity_rh / 100.0,
                lot.osmolarity_ms / 5.0,
                l_gen / 3.0,
            )
            cos = cosine_similarity(q_vec, l_vec)
            # Penalize steep temperature mismatch smoothly in [-1, 1]
            temp_gap_penalty = abs(lot.opt_temp_c - query.target_temp_c) * 0.02
            scores[lot.lot_id] = max(-1.0, cos - temp_gap_penalty)
        return scores

    def compute_shelf_affinity_scores(
        self,
        query: NormalizedFlaskQuery,
        bm25_scores: dict[str, float],
    ) -> dict[str, float]:
        """Compute shelf-life adequacy combined with co-cultivar collaborative affinity."""
        # Top lexical anchors serve as collaborative seed cultivars
        top_seeds = {
            lot_id
            for lot_id, sc in sorted(bm25_scores.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
            if sc > 0.0
        }
        scores: dict[str, float] = {}
        for lot in self._lots:
            if lot.available_flasks <= 0:
                scores[lot.lot_id] = 0.0
                continue
            margin = lot.shelf_days_left - query.target_shelf_days
            if margin >= 0:
                shelf_term = 1.0 / (1.0 + 0.04 * margin)
            else:
                # Near-expiry lots receive steep exponential decay
                shelf_term = math.exp(0.35 * margin)

            co_hits = sum(1 for neighbor in lot.co_cultivars if neighbor in top_seeds)
            co_norm = co_hits / max(1.0, math.sqrt(max(1, len(lot.co_cultivars)) * max(1, len(top_seeds))))
            stock_ratio = min(1.0, lot.available_flasks / max(1, query.requested_flasks))
            scores[lot.lot_id] = 0.55 * shelf_term + 0.25 * co_norm + 0.20 * stock_ratio
        return scores

    @staticmethod
    def rank_channel(scores: dict[str, float]) -> dict[str, int]:
        """Convert raw scores to 1-based deterministic ranks (ties broken by lot_id)."""
        ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        return {lot_id: idx for idx, (lot_id, _) in enumerate(ordered, start=1)}

    @staticmethod
    def fuse_channels(
        bm25_scores: dict[str, float],
        thermo_scores: dict[str, float],
        shelf_scores: dict[str, float],
        weights: ChannelFusionWeights,
    ) -> tuple[dict[str, float], dict[str, int], dict[str, int], dict[str, int]]:
        """Fuse heterogeneous channel scores via rank-only RRF or empirical quantile calibration."""
        all_ids = sorted(set(bm25_scores) | set(thermo_scores) | set(shelf_scores))
        if not all_ids:
            return {}, {}, {}, {}

        b_map = {lid: bm25_scores.get(lid, 0.0) for lid in all_ids}
        t_map = {lid: thermo_scores.get(lid, 0.0) for lid in all_ids}
        s_map = {lid: shelf_scores.get(lid, 0.0) for lid in all_ids}

        rank_b = NurseryMultiRecallService.rank_channel(b_map)
        rank_t = NurseryMultiRecallService.rank_channel(t_map)
        rank_s = NurseryMultiRecallService.rank_channel(s_map)

        n_items = len(all_ids)
        fused: dict[str, float] = {}
        mode = weights.fusion_mode

        for lid in all_ids:
            if mode == "quantile":
                denom = max(1, n_items - 1)
                qb = (n_items - rank_b[lid]) / denom
                qt = (n_items - rank_t[lid]) / denom
                qs = (n_items - rank_s[lid]) / denom
                fused[lid] = weights.bm25 * qb + weights.thermo_light * qt + weights.shelf_affinity * qs
            else:
                k = weights.rrf_k
                fused[lid] = (
                    weights.bm25 / (k + rank_b[lid])
                    + weights.thermo_light / (k + rank_t[lid])
                    + weights.shelf_affinity / (k + rank_s[lid])
                )
        return fused, rank_b, rank_t, rank_s

    def recall(
        self,
        query: NormalizedFlaskQuery,
        top_k: int = 12,
        fusion_mode: str | None = None,
    ) -> RecallResult:
        """Execute three-channel recall and return scale-invariant top-k candidates."""
        active_mode = (fusion_mode or self._weights.fusion_mode).lower()
        if not self._lots:
            return RecallResult(
                query_id=query.query_id,
                candidates=(),
                total_catalog_size=0,
                fusion_mode=active_mode,
                status_code="EMPTY_CATALOG",
            )

        weights = ChannelFusionWeights(
            bm25=self._weights.bm25,
            thermo_light=self._weights.thermo_light,
            shelf_affinity=self._weights.shelf_affinity,
            rrf_k=self._weights.rrf_k,
            fusion_mode=active_mode,
        )

        bm25_raw = self.compute_bm25_scores(query.tokens)
        thermo_raw = self.compute_thermo_light_scores(query)
        shelf_raw = self.compute_shelf_affinity_scores(query, bm25_raw)

        fused_map, rank_b, rank_t, rank_s = self.fuse_channels(bm25_raw, thermo_raw, shelf_raw, weights)
        lot_lookup = {lot.lot_id: lot for lot in self._lots}

        ordered_ids = sorted(fused_map, key=lambda lid: (-fused_map[lid], lid))[: max(1, top_k)]
        candidates = tuple(
            RecallCandidate(
                lot=lot_lookup[lid],
                bm25_raw=bm25_raw[lid],
                thermo_raw=thermo_raw[lid],
                shelf_raw=shelf_raw[lid],
                bm25_rank=rank_b[lid],
                thermo_rank=rank_t[lid],
                shelf_rank=rank_s[lid],
                fused_score=fused_map[lid],
                fusion_mode=active_mode,
            )
            for lid in ordered_ids
        )

        has_lexical_hit = any(bm25_raw[c.lot.lot_id] > 0.0 for c in candidates)
        status = "OK" if (has_lexical_hit and not query.is_empty_query) else "NO_LEXICAL_MATCH_FALLBACK"
        return RecallResult(
            query_id=query.query_id,
            candidates=candidates,
            total_catalog_size=len(self._lots),
            fusion_mode=active_mode,
            status_code=status,
        )
