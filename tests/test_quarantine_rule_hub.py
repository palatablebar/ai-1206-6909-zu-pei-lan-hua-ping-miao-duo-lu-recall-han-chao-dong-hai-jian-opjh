"""Unit tests for quarantine_rule_hub WAL optimistic locking, rollback, and cache invalidation."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from orchid_flask_recall.frost_quarantine_gate import FrostQuarantineGateService, QuarantineFrostRule
from orchid_flask_recall.orchid_dispatch_log import OrchidDispatchLogService
from orchid_flask_recall.orchid_ips_calibrator import OrchidIpsCalibratorService
from orchid_flask_recall.quarantine_rule_hub import QuarantineRuleHubService
from orchid_flask_recall.wal_vault import WalConcurrencyConflict

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestQuarantineRuleHub(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "rules.sqlite3"
        policy = json.loads((REPO_ROOT / "configs" / "nursery_policy.json").read_text(encoding="utf-8"))
        self.initial_rules = policy["quarantine_and_frost_rules"]
        self.hub = QuarantineRuleHubService(self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_seed_is_idempotent_and_preserves_version_one(self) -> None:
        s1 = self.hub.ensure_seeded(self.initial_rules)
        s2 = self.hub.ensure_seeded(self.initial_rules)
        self.assertEqual(s1.version, 1)
        self.assertEqual(s2.version, 1)
        self.assertEqual(s1.config_hash, s2.config_hash)

    def test_publish_increments_version_and_updates_config_hash(self) -> None:
        s1 = self.hub.ensure_seeded(self.initial_rules)
        new_rules = list(self.initial_rules) + [
            {
                "rule_id": "RULE_EXTRA_FROST",
                "category": "FROST_LOCKDOWN",
                "priority": 70,
                "region_pattern": "EAST_COAST",
                "genus_pattern": "*",
                "min_safe_temp_c": 8.0,
                "hard_freeze_floor_c": 0.0,
                "min_shelf_days": 10,
                "allow_heated_pack": True,
                "effective_from": "2026-12-01T00:00:00Z",
                "effective_until": "2027-02-01T00:00:00Z",
                "reason": "Temporary east coast freeze guard",
            }
        ]
        res = self.hub.publish_rule_version(new_rules, expected_version=s1.version, operator="tester")
        self.assertEqual(res.snapshot.version, 2)
        self.assertNotEqual(res.snapshot.config_hash, s1.config_hash)
        self.assertEqual(self.hub.get_active_snapshot().version, 2)

    def test_optimistic_lock_rejects_stale_expected_version(self) -> None:
        s1 = self.hub.ensure_seeded(self.initial_rules)
        self.hub.publish_rule_version(self.initial_rules, expected_version=s1.version, operator="writer-a")

        with self.assertRaises(WalConcurrencyConflict) as ctx:
            self.hub.publish_rule_version(self.initial_rules, expected_version=s1.version, operator="writer-b")

        self.assertEqual(ctx.exception.expected_version, 1)
        self.assertEqual(ctx.exception.actual_version, 2)
        self.assertEqual(self.hub.get_active_snapshot().version, 2)

    def test_rollback_creates_monotonic_version_and_restores_payload(self) -> None:
        s1 = self.hub.ensure_seeded(self.initial_rules)
        modified = self.initial_rules[:2]
        res2 = self.hub.publish_rule_version(modified, expected_version=s1.version, operator="admin")
        self.assertEqual(len(res2.snapshot.rules), 2)

        res3 = self.hub.rollback_to_version(
            target_version=1,
            expected_version=res2.snapshot.version,
            operator="admin",
        )
        self.assertEqual(res3.action, "ROLLBACK")
        self.assertEqual(res3.snapshot.version, 3)
        self.assertEqual(res3.snapshot.source_version, 1)
        self.assertEqual(len(res3.snapshot.rules), len(s1.rules))
        self.assertNotEqual(res3.snapshot.config_hash, res2.snapshot.config_hash)

    def test_publish_broadcasts_invalidation_to_three_downstream_modules(self) -> None:
        s1 = self.hub.ensure_seeded(self.initial_rules)
        gate = FrostQuarantineGateService(
            [QuarantineFrostRule.from_dict(r) for r in s1.rules],
            config_hash=s1.config_hash,
        )
        cal = OrchidIpsCalibratorService(config_hash=s1.config_hash)
        log = OrchidDispatchLogService(self.db_path, config_hash=s1.config_hash)

        self.hub.bind_downstream_services(gate, cal, log)
        res = self.hub.publish_rule_version(self.initial_rules, expected_version=s1.version, operator="ops")

        new_hash = res.snapshot.config_hash
        self.assertEqual(gate.config_hash, new_hash)
        self.assertEqual(cal.config_hash, new_hash)
        self.assertEqual(log.config_hash, new_hash)
        self.assertEqual(gate.invalidation_count, 1)
        self.assertEqual(cal.invalidation_count, 1)
        self.assertEqual(log.invalidation_count, 1)
        self.assertEqual(len(res.invalidated_modules), 3)

    def test_list_versions_and_missing_rollback_target_error(self) -> None:
        s1 = self.hub.ensure_seeded(self.initial_rules)
        versions = self.hub.list_versions()
        self.assertEqual([v.version for v in versions], [1])

        with self.assertRaises(LookupError):
            self.hub.rollback_to_version(target_version=99, expected_version=s1.version)


if __name__ == "__main__":
    unittest.main()
