"""Query cleaning, fullwidth/halfwidth normalization, and default fallback service."""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

from .contracts import (
    DEFAULT_FORECAST_TEMP_C,
    DEFAULT_GENERATION,
    DEFAULT_MEDIUM,
    DEFAULT_REGION,
    DEFAULT_REQUESTED_FLASKS,
    DEFAULT_SHELF_DAYS,
    DEFAULT_TARGET_HUMIDITY_RH,
    DEFAULT_TARGET_LUX_KLUX,
    DEFAULT_TARGET_TEMP_C,
    FlaskQueryRequest,
    NormalizedFlaskQuery,
    TokenSpan,
)

ZERO_WIDTH_CHARS = frozenset({"\ufeff", "\u200b", "\u200c", "\u200d", "\u2060", "\u00a0"})

GENUS_ALIASES: dict[str, str] = {
    "蝴蝶兰": "Phalaenopsis",
    "PHAL": "Phalaenopsis",
    "PHALAENOPSIS": "Phalaenopsis",
    "DTPS": "Phalaenopsis",
    "大花蕙兰": "Cymbidium",
    "国兰": "Cymbidium",
    "蕙兰": "Cymbidium",
    "CYMB": "Cymbidium",
    "CYMBIDIUM": "Cymbidium",
    "石斛": "Dendrobium",
    "春石斛": "Dendrobium",
    "石斛兰": "Dendrobium",
    "DEND": "Dendrobium",
    "DENDROBIUM": "Dendrobium",
    "文心兰": "Oncidium",
    "跳舞兰": "Oncidium",
    "ONC": "Oncidium",
    "ONCIDIUM": "Oncidium",
    "卡特兰": "Cattleya",
    "CATT": "Cattleya",
    "CATTLEYA": "Cattleya",
    "兜兰": "Paphiopedilum",
    "拖鞋兰": "Paphiopedilum",
    "PAPH": "Paphiopedilum",
    "PAPHIOPEDILUM": "Paphiopedilum",
}

COLOR_ALIASES: dict[str, str] = {
    "白花": "白花",
    "纯白": "白花",
    "雪白": "白花",
    "粉红": "粉红",
    "粉花": "粉红",
    "浅粉": "粉红",
    "紫红": "紫红",
    "大红": "紫红",
    "紫花": "紫红",
    "红花": "紫红",
    "黄花": "黄花",
    "金黄": "黄花",
    "柠檬黄": "黄花",
    "复色": "复色",
    "双色": "复色",
    "斑点": "复色",
}

GENERATION_ALIASES: dict[str, str] = {
    "F1": "F1",
    "母瓶": "F1",
    "原球茎": "F1",
    "增殖瓶": "F1",
    "F2": "F2",
    "继代瓶": "F2",
    "壮苗瓶": "F2",
    "生根瓶": "F2",
    "F3": "F3",
    "炼苗瓶": "F3",
    "出瓶苗": "F3",
    "成品瓶": "F3",
}

MEDIUM_ALIASES: dict[str, str] = {
    "1/2MS": "1/2MS",
    "半量MS": "1/2MS",
    "MS": "MS",
    "全量MS": "MS",
    "VW": "VW",
    "KC": "KC",
    "HYPONEX": "HYPONEX",
    "花宝": "HYPONEX",
}

CULTIVAR_KEYWORDS: tuple[str, ...] = (
    "V3",
    "大白花",
    "大辣椒",
    "粉冠军",
    "满天红",
    "黄金甲",
    "雪山",
    "红贵妃",
    "粉玉兰",
    "夏威夷",
    "香水",
    "金凤",
    "绿魔",
    "摩帝",
    "紫水晶",
)

REGION_ALIASES: dict[str, str] = {
    "华北": "NORTH_COLD",
    "东北": "NORTH_COLD",
    "NORTH": "NORTH_COLD",
    "NORTH_COLD": "NORTH_COLD",
    "华中": "CENTRAL_BASIN",
    "中部": "CENTRAL_BASIN",
    "CENTRAL_BASIN": "CENTRAL_BASIN",
    "华东": "EAST_COAST",
    "EAST_COAST": "EAST_COAST",
    "华南": "SOUTH_WARM",
    "SOUTH_WARM": "SOUTH_WARM",
    "高原": "HIGHLAND_KM",
    "昆明": "HIGHLAND_KM",
    "HIGHLAND_KM": "HIGHLAND_KM",
    "QUAR_ZONE_YN_WEST": "QUAR_ZONE_YN_WEST",
    "QUAR_ZONE_GD_SOUTH": "QUAR_ZONE_GD_SOUTH",
}

ALNUM_OR_SLASH_RE = re.compile(r"[A-Za-z0-9]+(?:/[A-Za-z0-9]+)*")
CJK_SEQ_RE = re.compile(r"[\u4e00-\u9fff]+")


def normalize_text_with_offsets(raw_text: str) -> tuple[str, list[tuple[int, int]]]:
    """Normalize fullwidth characters to halfwidth while mapping indices back to raw_text."""
    norm_chars: list[str] = []
    index_map: list[tuple[int, int]] = []
    raw_bytes_prefix = [0]
    for ch in raw_text:
        raw_bytes_prefix.append(raw_bytes_prefix[-1] + len(ch.encode("utf-8")))

    prev_space = False
    for idx, ch in enumerate(raw_text):
        if ch in ZERO_WIDTH_CHARS or unicodedata.category(ch) == "Cf":
            continue
        if ch == "\u3000" or ch.isspace():
            if norm_chars and not prev_space:
                norm_chars.append(" ")
                index_map.append((idx, idx + 1))
                prev_space = True
            continue
        mapped = unicodedata.normalize("NFKC", ch)
        if mapped in {"／", "⁄"}:
            mapped = "/"
        for sub_ch in mapped:
            norm_chars.append(sub_ch)
            index_map.append((idx, idx + 1))
        prev_space = False

    while norm_chars and norm_chars[-1] == " ":
        norm_chars.pop()
        index_map.pop()

    return "".join(norm_chars), index_map


def _build_byte_prefix(raw_text: str) -> list[int]:
    prefix = [0]
    for ch in raw_text:
        prefix.append(prefix[-1] + len(ch.encode("utf-8")))
    return prefix


class FlaskQueryIntakeService:
    """Normalizes buyer flask queries, resolves orchid vocabulary, and applies safe defaults."""

    def normalize_batch(self, requests: Iterable[FlaskQueryRequest]) -> list[NormalizedFlaskQuery]:
        return [self.normalize(req) for req in requests]

    def normalize(self, request: FlaskQueryRequest) -> NormalizedFlaskQuery:
        raw_text = request.raw_text or ""
        cleaned_raw, index_map = normalize_text_with_offsets(raw_text)
        cleaned_upper = re.sub(r"\s+", " ", cleaned_raw).strip()
        byte_prefix = _build_byte_prefix(raw_text)

        tokens: list[str] = []
        spans: list[TokenSpan] = []

        if cleaned_upper:
            self._tokenize_with_spans(raw_text, cleaned_raw, index_map, byte_prefix, tokens, spans)

        upper_joined = cleaned_upper.upper().replace("1 / 2", "1/2")
        genus = self._match_alias(upper_joined, tokens, GENUS_ALIASES)
        color = self._match_alias(cleaned_upper, tokens, COLOR_ALIASES)
        explicit_generation = self._match_alias(upper_joined, tokens, GENERATION_ALIASES)
        explicit_medium = self._match_alias(upper_joined, tokens, MEDIUM_ALIASES)
        generation = explicit_generation
        medium = explicit_medium

        cultivar_hints = tuple(
            kw for kw in CULTIVAR_KEYWORDS if kw.upper() in upper_joined or kw in cleaned_upper
        )

        defaults_applied: list[str] = []
        warnings: list[str] = []

        if generation is None:
            generation = DEFAULT_GENERATION
            defaults_applied.append(f"generation={DEFAULT_GENERATION}")

        if medium is None:
            medium = DEFAULT_MEDIUM
            defaults_applied.append(f"medium={DEFAULT_MEDIUM}")

        region_raw = (request.destination_region or "").strip()
        if not region_raw:
            destination_region = DEFAULT_REGION
            defaults_applied.append(f"destination_region={DEFAULT_REGION}")
        else:
            destination_region = REGION_ALIASES.get(region_raw.upper(), REGION_ALIASES.get(region_raw, region_raw))

        if request.forecast_temp_c is None:
            forecast_temp_c = DEFAULT_FORECAST_TEMP_C
            defaults_applied.append(f"forecast_temp_c={DEFAULT_FORECAST_TEMP_C}")
        else:
            forecast_temp_c = max(-40.0, min(50.0, float(request.forecast_temp_c)))
            if forecast_temp_c != float(request.forecast_temp_c):
                warnings.append("FORECAST_TEMP_CLAMPED")

        if request.requested_flasks is None or request.requested_flasks <= 0:
            requested_flasks = DEFAULT_REQUESTED_FLASKS
            defaults_applied.append(f"requested_flasks={DEFAULT_REQUESTED_FLASKS}")
            if request.requested_flasks is not None and request.requested_flasks <= 0:
                warnings.append("NON_POSITIVE_FLASKS_DEFAULTED")
        else:
            requested_flasks = int(request.requested_flasks)

        if request.target_shelf_days is None or request.target_shelf_days <= 0:
            target_shelf_days = DEFAULT_SHELF_DAYS
            defaults_applied.append(f"target_shelf_days={DEFAULT_SHELF_DAYS}")
            if request.target_shelf_days is not None and request.target_shelf_days <= 0:
                warnings.append("NON_POSITIVE_SHELF_DAYS_DEFAULTED")
        else:
            target_shelf_days = int(request.target_shelf_days)

        target_temp_c = float(request.target_temp_c) if request.target_temp_c is not None else self._default_genus_temp(genus)
        if request.target_temp_c is None:
            defaults_applied.append(f"target_temp_c={target_temp_c}")

        target_lux_klux = float(request.target_lux_klux) if request.target_lux_klux is not None else DEFAULT_TARGET_LUX_KLUX
        target_humidity_rh = float(request.target_humidity_rh) if request.target_humidity_rh is not None else DEFAULT_TARGET_HUMIDITY_RH

        is_empty = len(tokens) == 0
        if is_empty:
            warnings.append("EMPTY_OR_WHITESPACE_QUERY")

        canonical_tokens = self._enrich_tokens(
            tokens,
            genus,
            color,
            explicit_generation,
            explicit_medium,
            cultivar_hints,
        )

        return NormalizedFlaskQuery(
            query_id=request.query_id,
            raw_text=raw_text,
            cleaned_text=cleaned_upper,
            tokens=tuple(canonical_tokens),
            token_spans=tuple(spans),
            genus=genus,
            cultivar_hints=cultivar_hints,
            color=color,
            generation=generation,
            medium=medium,
            destination_region=destination_region,
            forecast_temp_c=forecast_temp_c,
            requested_flasks=requested_flasks,
            target_shelf_days=target_shelf_days,
            heated_pack=bool(request.heated_pack),
            target_temp_c=target_temp_c,
            target_lux_klux=target_lux_klux,
            target_humidity_rh=target_humidity_rh,
            timestamp_utc=request.timestamp_utc,
            defaults_applied=tuple(defaults_applied),
            warnings=tuple(warnings),
            is_empty_query=is_empty,
        )

    def _tokenize_with_spans(
        self,
        raw_text: str,
        cleaned_raw: str,
        index_map: list[tuple[int, int]],
        byte_prefix: list[int],
        tokens: list[str],
        spans: list[TokenSpan],
    ) -> None:
        pos = 0
        n = len(cleaned_raw)
        while pos < n:
            if cleaned_raw[pos] == " ":
                pos += 1
                continue
            m_alnum = ALNUM_OR_SLASH_RE.match(cleaned_raw, pos)
            if m_alnum:
                end = m_alnum.end()
                tok = m_alnum.group(0).upper()
                self._append_span(raw_text, tok, pos, end, index_map, byte_prefix, tokens, spans)
                pos = end
                continue
            m_cjk = CJK_SEQ_RE.match(cleaned_raw, pos)
            if m_cjk:
                end = m_cjk.end()
                tok = m_cjk.group(0)
                self._append_span(raw_text, tok, pos, end, index_map, byte_prefix, tokens, spans)
                pos = end
                continue
            pos += 1

    def _append_span(
        self,
        raw_text: str,
        token: str,
        norm_start: int,
        norm_end: int,
        index_map: list[tuple[int, int]],
        byte_prefix: list[int],
        tokens: list[str],
        spans: list[TokenSpan],
    ) -> None:
        c_start = index_map[norm_start][0]
        c_end = index_map[norm_end - 1][1]
        b_start = byte_prefix[c_start]
        b_end = byte_prefix[c_end]
        tokens.append(token)
        spans.append(
            TokenSpan(
                token=token,
                raw_slice=raw_text[c_start:c_end],
                char_start=c_start,
                char_end=c_end,
                byte_start=b_start,
                byte_end=b_end,
            )
        )

    def _match_alias(self, text: str, tokens: list[str], aliases: dict[str, str]) -> str | None:
        for alias in sorted(aliases, key=len, reverse=True):
            alias_upper = alias.upper()
            if alias_upper in text.upper() or any(tok.upper() == alias_upper for tok in tokens):
                return aliases[alias]
        return None

    def _default_genus_temp(self, genus: str | None) -> float:
        if genus == "Cymbidium":
            return 18.5
        if genus == "Paphiopedilum":
            return 19.5
        if genus == "Dendrobium":
            return 21.5
        return DEFAULT_TARGET_TEMP_C

    def _enrich_tokens(
        self,
        raw_tokens: list[str],
        genus: str | None,
        color: str | None,
        generation: str | None,
        medium: str | None,
        cultivar_hints: tuple[str, ...],
    ) -> list[str]:
        seen: list[str] = []
        for tok in raw_tokens:
            if tok not in seen:
                seen.append(tok)
            if len(tok) >= 2 and all("\u4e00" <= ch <= "\u9fff" for ch in tok):
                for idx in range(len(tok) - 1):
                    bg = tok[idx : idx + 2]
                    if bg not in seen:
                        seen.append(bg)
        for extra in (genus, color, generation, medium, *cultivar_hints):
            if extra and extra not in seen:
                seen.append(extra)
        return seen
