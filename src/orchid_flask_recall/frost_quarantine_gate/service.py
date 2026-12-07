"""Frost-wave lockdown and quarantine embargo arbitration service with rule-order invariance."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Iterable

from .contracts import (
    CATEGORY_PRIORITY,
    GateCheckInput,
    GateDecision,
    QuarantineFrostRule,
)


def parse_utc_timestamp(value: str) -> datetime:
    """Parse ISO-8601 timestamp string (including trailing Z) to UTC-aware datetime."""
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class FrostQuarantineGateService:
    """Arbitrates quarantine embargoes and frost protection rules deterministically."""

    def __init__(
        self,
        rules: Iterable[QuarantineFrostRule] = (),
        config_hash: str = "bootstrap-v1",
        rule_loader: Callable[[], Iterable[QuarantineFrostRule]] | None = None,
    ) -> None:
        self._config_hash = config_hash
        self._rules: tuple[QuarantineFrostRule, ...] = ()
        self._rule_loader = rule_loader
        self._cache: dict[tuple[str, str, str, str, float, int, bool, str], GateDecision] = {}
        self._cache_hits = 0
        self._cache_misses = 0
        self._invalidation_count = 0
        self.update_rules(rules, config_hash)

    def set_rule_loader(self, loader: Callable[[], Iterable[QuarantineFrostRule]]) -> None:
        """Attach a callback used to refresh active rules upon cache invalidation."""
        self._rule_loader = loader

    @property
    def config_hash(self) -> str:
        return self._config_hash

    @property
    def invalidation_count(self) -> int:
        return self._invalidation_count

    def update_rules(self, rules: Iterable[QuarantineFrostRule], config_hash: str) -> None:
        """Replace active rule set in canonical priority order and clear decision cache."""
        self._rules = tuple(
            sorted(
                rules,
                key=lambda r: (
                    -CATEGORY_PRIORITY.get(r.category, r.priority),
                    -r.priority,
                    r.rule_id,
                ),
            )
        )
        self._config_hash = config_hash
        self._cache.clear()

    def invalidate_cache(self, new_config_hash: str, new_rules: Iterable[QuarantineFrostRule] | None = None) -> None:
        """Invalidate cached gate verdicts upon upstream rule version publication/rollback."""
        self._invalidation_count += 1
        self._cache.clear()
        self._config_hash = new_config_hash
        if new_rules is not None:
            self.update_rules(new_rules, new_config_hash)
        elif self._rule_loader is not None:
            self.update_rules(self._rule_loader(), new_config_hash)

    def cache_stats(self) -> dict[str, int | str]:
        return {
            "config_hash": self._config_hash,
            "entries": len(self._cache),
            "hits": self._cache_hits,
            "misses": self._cache_misses,
            "invalidation_count": self._invalidation_count,
        }

    def arbitrate_batch(self, items: Iterable[GateCheckInput]) -> list[GateDecision]:
        return [self.arbitrate(item) for item in items]

    def arbitrate(self, item: GateCheckInput) -> GateDecision:
        """Evaluate all active rules and select the highest-priority triggered verdict."""
        cache_key = (
            self._config_hash,
            item.lot_id,
            item.origin_region,
            item.destination_region,
            round(item.forecast_temp_c, 3),
            item.shelf_days_left,
            item.heated_pack,
            item.check_time_utc,
        )
        cached = self._cache.get(cache_key)
        if cached is not None:
            self._cache_hits += 1
            return GateDecision(
                lot_id=cached.lot_id,
                verdict=cached.verdict,
                is_dispatchable=cached.is_dispatchable,
                winning_rule_id=cached.winning_rule_id,
                winning_category=cached.winning_category,
                winning_priority=cached.winning_priority,
                reason_code=cached.reason_code,
                reason_detail=cached.reason_detail,
                config_hash=cached.config_hash,
                triggered_rules=cached.triggered_rules,
                overridden_rules=cached.overridden_rules,
                from_cache=True,
            )

        self._cache_misses += 1
        check_dt = parse_utc_timestamp(item.check_time_utc)
        matches: list[tuple[int, QuarantineFrostRule, str, bool, str]] = []

        for rule in self._rules:
            if not self._rule_matches_scope(rule, item, check_dt):
                continue
            eval_outcome = self._evaluate_rule_condition(rule, item)
            if eval_outcome is not None:
                verdict, dispatchable, reason_code = eval_outcome
                eff_prio = max(rule.priority, CATEGORY_PRIORITY.get(rule.category, 10))
                matches.append((eff_prio, rule, verdict, dispatchable, reason_code))

        if not matches:
            decision = self._fallback_decision(item)
        else:
            matches.sort(key=lambda entry: (-entry[0], entry[1].rule_id))
            win_prio, win_rule, win_verdict, win_ok, win_code = matches[0]
            triggered_ids = tuple(entry[1].rule_id for entry in matches)
            overridden_ids = tuple(
                f"{entry[1].rule_id}({entry[1].category})" for entry in matches[1:]
            )
            decision = GateDecision(
                lot_id=item.lot_id,
                verdict=win_verdict,
                is_dispatchable=win_ok,
                winning_rule_id=win_rule.rule_id,
                winning_category=win_rule.category,
                winning_priority=win_prio,
                reason_code=win_code,
                reason_detail=win_rule.reason or f"{win_rule.category} triggered",
                config_hash=self._config_hash,
                triggered_rules=triggered_ids,
                overridden_rules=overridden_ids,
                from_cache=False,
            )

        self._cache[cache_key] = decision
        return decision

    def _rule_matches_scope(self, rule: QuarantineFrostRule, item: GateCheckInput, check_dt: datetime) -> bool:
        start_dt = parse_utc_timestamp(rule.effective_from)
        end_dt = parse_utc_timestamp(rule.effective_until)
        # Half-open window [start, end)
        if not (start_dt <= check_dt < end_dt):
            return False

        genus_ok = rule.genus_pattern == "*" or rule.genus_pattern.lower() == item.genus.lower()
        if not genus_ok:
            return False

        if rule.region_pattern == "*":
            return True
        return rule.region_pattern in {item.origin_region, item.destination_region}

    def _evaluate_rule_condition(
        self,
        rule: QuarantineFrostRule,
        item: GateCheckInput,
    ) -> tuple[str, bool, str] | None:
        cat = rule.category
        if cat == "QUARANTINE_EMBARGO":
            return ("BLOCK_QUARANTINE", False, "QUARANTINE_ZONE_EMBARGO")

        if cat == "FROST_LOCKDOWN":
            effective_safe = max(rule.min_safe_temp_c, item.lot_min_safe_temp_c)
            if item.forecast_temp_c < rule.hard_freeze_floor_c:
                return ("HOLD_FROST", False, "SEVERE_FREEZE_BELOW_FLOOR")
            if item.forecast_temp_c < effective_safe:
                if item.heated_pack and rule.allow_heated_pack:
                    return ("ALLOW_INSULATED", True, "FROST_MITIGATED_HEATED_PACK")
                return ("HOLD_FROST", False, "FROST_BELOW_SAFE_TEMP")
            return None

        if cat == "EXPIRY_GUARD":
            if item.shelf_days_left < rule.min_shelf_days:
                return ("HOLD_SHELF", False, "INSUFFICIENT_SHELF_DAYS")
            return None

        if cat == "BASELINE_RELEASE":
            effective_safe = max(rule.min_safe_temp_c, item.lot_min_safe_temp_c)
            if item.shelf_days_left < rule.min_shelf_days:
                return ("HOLD_SHELF", False, "BASELINE_SHELF_SHORT")
            if item.forecast_temp_c < rule.hard_freeze_floor_c:
                return ("HOLD_FROST", False, "BASELINE_HARD_FREEZE")
            if item.forecast_temp_c < effective_safe and not (item.heated_pack and rule.allow_heated_pack):
                return ("HOLD_FROST", False, "BASELINE_FROST_HOLD")
            return ("RELEASE", True, "BASELINE_CLEAR")

        return None

    def _fallback_decision(self, item: GateCheckInput) -> GateDecision:
        if item.forecast_temp_c < item.lot_min_safe_temp_c and not item.heated_pack:
            return GateDecision(
                lot_id=item.lot_id,
                verdict="HOLD_FROST",
                is_dispatchable=False,
                winning_rule_id="FALLBACK_THERMAL",
                winning_category="FROST_LOCKDOWN",
                winning_priority=70,
                reason_code="LOT_MIN_SAFE_TEMP_GUARD",
                reason_detail="No explicit rule matched; blocked by cultivar thermal floor",
                config_hash=self._config_hash,
            )
        return GateDecision(
            lot_id=item.lot_id,
            verdict="RELEASE",
            is_dispatchable=True,
            winning_rule_id="FALLBACK_RELEASE",
            winning_category="BASELINE_RELEASE",
            winning_priority=10,
            reason_code="DEFAULT_RELEASE",
            reason_detail="No frost or quarantine restriction triggered",
            config_hash=self._config_hash,
        )
