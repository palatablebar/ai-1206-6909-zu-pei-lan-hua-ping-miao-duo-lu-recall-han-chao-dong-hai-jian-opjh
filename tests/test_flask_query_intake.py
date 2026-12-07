"""Unit tests for flask_query_intake normalization, offset mapping, and defaults."""

from __future__ import annotations

import unittest

from orchid_flask_recall.flask_query_intake import (
    DEFAULT_GENERATION,
    DEFAULT_MEDIUM,
    DEFAULT_REQUESTED_FLASKS,
    DEFAULT_SHELF_DAYS,
    FlaskQueryIntakeService,
    FlaskQueryRequest,
)


class TestFlaskQueryIntake(unittest.TestCase):
    def setUp(self) -> None:
        self.service = FlaskQueryIntakeService()

    def test_fullwidth_bom_and_zero_width_normalization(self) -> None:
        raw = "\ufeffＶ３　白花　蝴蝶兰　Ｆ３　１／２ＭＳ\u200b"
        req = FlaskQueryRequest(query_id="Q1", raw_text=raw)
        norm = self.service.normalize(req)

        self.assertEqual(norm.cleaned_text, "V3 白花 蝴蝶兰 F3 1/2MS")
        self.assertEqual(norm.genus, "Phalaenopsis")
        self.assertEqual(norm.color, "白花")
        self.assertEqual(norm.generation, "F3")
        self.assertEqual(norm.medium, "1/2MS")
        self.assertIn("V3", norm.cultivar_hints)
        self.assertFalse(norm.is_empty_query)

    def test_char_and_utf8_byte_offsets_align_with_raw_text(self) -> None:
        raw = "\ufeff　大辣椒　Ｆ２　１／２ＭＳ\u200b"
        norm = self.service.normalize(FlaskQueryRequest(query_id="Q2", raw_text=raw))
        raw_bytes = raw.encode("utf-8")

        self.assertGreaterEqual(len(norm.token_spans), 3)
        for span in norm.token_spans:
            self.assertEqual(raw[span.char_start : span.char_end], span.raw_slice)
            self.assertEqual(
                raw_bytes[span.byte_start : span.byte_end].decode("utf-8"),
                span.raw_slice,
            )

    def test_missing_parameters_receive_domain_defaults(self) -> None:
        req = FlaskQueryRequest(query_id="Q3", raw_text="大花蕙兰 雪山")
        norm = self.service.normalize(req)

        self.assertEqual(norm.genus, "Cymbidium")
        self.assertEqual(norm.generation, DEFAULT_GENERATION)
        self.assertEqual(norm.medium, DEFAULT_MEDIUM)
        self.assertEqual(norm.requested_flasks, DEFAULT_REQUESTED_FLASKS)
        self.assertEqual(norm.target_shelf_days, DEFAULT_SHELF_DAYS)
        self.assertEqual(norm.target_temp_c, 18.5)
        self.assertTrue(any("generation=F3" in d for d in norm.defaults_applied))
        self.assertTrue(any("medium=1/2MS" in d for d in norm.defaults_applied))

    def test_empty_and_whitespace_query_sets_warning_flag(self) -> None:
        req = FlaskQueryRequest(query_id="Q4", raw_text="\ufeff  \u3000\u200b ")
        norm = self.service.normalize(req)

        self.assertTrue(norm.is_empty_query)
        self.assertEqual(norm.cleaned_text, "")
        self.assertIn("EMPTY_OR_WHITESPACE_QUERY", norm.warnings)

    def test_chinese_aliases_map_to_canonical_cultivar_fields(self) -> None:
        req = FlaskQueryRequest(
            query_id="Q5",
            raw_text="黄金甲 金黄 蝴蝶兰 继代瓶 花宝",
            destination_region="华北",
            forecast_temp_c=3.0,
            requested_flasks=40,
        )
        norm = self.service.normalize(req)

        self.assertEqual(norm.genus, "Phalaenopsis")
        self.assertEqual(norm.color, "黄花")
        self.assertEqual(norm.generation, "F2")
        self.assertEqual(norm.medium, "HYPONEX")
        self.assertEqual(norm.destination_region, "NORTH_COLD")
        self.assertEqual(norm.requested_flasks, 40)

    def test_non_positive_flasks_and_extreme_temperature_clamped(self) -> None:
        req = FlaskQueryRequest(
            query_id="Q6",
            raw_text="石斛兰",
            forecast_temp_c=-99.0,
            requested_flasks=-5,
            target_shelf_days=0,
        )
        norm = self.service.normalize(req)

        self.assertEqual(norm.forecast_temp_c, -40.0)
        self.assertEqual(norm.requested_flasks, DEFAULT_REQUESTED_FLASKS)
        self.assertEqual(norm.target_shelf_days, DEFAULT_SHELF_DAYS)
        self.assertIn("FORECAST_TEMP_CLAMPED", norm.warnings)
        self.assertIn("NON_POSITIVE_FLASKS_DEFAULTED", norm.warnings)
        self.assertIn("NON_POSITIVE_SHELF_DAYS_DEFAULTED", norm.warnings)


if __name__ == "__main__":
    unittest.main()
