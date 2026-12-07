"""SQLite WAL versioned rule hub with optimistic locking and downstream config_hash broadcast."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ..wal_vault import WalConcurrencyConflict, WalDatabase, canonical_json_hash
from .contracts import (
    InvalidationSubscriber,
    RuleInvalidationRecord,
    RulePublishResult,
    RuleVersionSnapshot,
)

RULE_HUB_DDL = [
    """
    CREATE TABLE IF NOT EXISTS rule_versions (
        version INTEGER PRIMARY KEY,
        config_hash TEXT NOT NULL,
        rules_json TEXT NOT NULL,
        operator TEXT NOT NULL,
        note TEXT NOT NULL,
        source_version INTEGER,
        created_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS rule_active_pointer (
        singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
        active_version INTEGER NOT NULL,
        active_config_hash TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS rule_invalidation_audit (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
        version INTEGER NOT NULL,
        old_config_hash TEXT NOT NULL,
        new_config_hash TEXT NOT NULL,
        target_module TEXT NOT NULL,
        status TEXT NOT NULL,
        recorded_at_utc TEXT NOT NULL
    )
    """,
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class QuarantineRuleHubService:
    """Manages versioned frost/quarantine rules with WAL optimistic locking and cache broadcast."""

    def __init__(self, db_path: str | Path) -> None:
        self._db = WalDatabase(db_path)
        self._db.ensure_schema(RULE_HUB_DDL)
        self._subscribers: dict[str, InvalidationSubscriber] = {}

    def register_subscriber(self, module_name: str, subscriber: InvalidationSubscriber) -> None:
        """Attach a downstream service that exposes invalidate_cache(new_config_hash)."""
        self._subscribers[module_name] = subscriber

    def bind_downstream_services(
        self,
        frost_gate: InvalidationSubscriber,
        ips_calibrator: InvalidationSubscriber,
        dispatch_log: InvalidationSubscriber,
    ) -> None:
        """Register the three standard downstream cache-holding services."""
        self.register_subscriber("frost_quarantine_gate", frost_gate)
        self.register_subscriber("orchid_ips_calibrator", ips_calibrator)
        self.register_subscriber("orchid_dispatch_log", dispatch_log)

    def ensure_seeded(
        self,
        initial_rules: Iterable[dict[str, Any]],
        operator: str = "system-seed",
        note: str = "initial nursery quarantine & frost policy",
    ) -> RuleVersionSnapshot:
        """Idempotently seed version 1 when the rule store is empty."""
        rules_list = self._canonicalize_rules(initial_rules)
        with self._db.immediate_transaction() as conn:
            row = conn.execute(
                "SELECT active_version FROM rule_active_pointer WHERE singleton_id = 1"
            ).fetchone()
            if row is not None:
                active_ver = int(row["active_version"])
                ver_row = conn.execute(
                    "SELECT * FROM rule_versions WHERE version = ?",
                    (active_ver,),
                ).fetchone()
                return self._row_to_snapshot(ver_row)

            now_iso = _utc_now_iso()
            config_hash = canonical_json_hash({"version": 1, "rules": rules_list})[:16]
            conn.execute(
                """
                INSERT INTO rule_versions
                    (version, config_hash, rules_json, operator, note, source_version, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (1, config_hash, json.dumps(rules_list, ensure_ascii=False), operator, note, None, now_iso),
            )
            conn.execute(
                """
                INSERT INTO rule_active_pointer (singleton_id, active_version, active_config_hash, updated_at_utc)
                VALUES (1, ?, ?, ?)
                """,
                (1, config_hash, now_iso),
            )
            return RuleVersionSnapshot(
                version=1,
                config_hash=config_hash,
                rules=tuple(rules_list),
                operator=operator,
                note=note,
                source_version=None,
                created_at_utc=now_iso,
            )

    def get_active_snapshot(self) -> RuleVersionSnapshot:
        """Return the currently active rule version snapshot."""
        with self._db.read_session() as conn:
            ptr = conn.execute(
                "SELECT active_version FROM rule_active_pointer WHERE singleton_id = 1"
            ).fetchone()
            if ptr is None:
                raise LookupError("Rule hub is not seeded yet")
            row = conn.execute(
                "SELECT * FROM rule_versions WHERE version = ?",
                (int(ptr["active_version"]),),
            ).fetchone()
            if row is None:
                raise LookupError(f"Active rule version {ptr['active_version']} missing")
            return self._row_to_snapshot(row)

    def list_versions(self) -> list[RuleVersionSnapshot]:
        """List all persisted rule versions in ascending version order."""
        with self._db.read_session() as conn:
            rows = conn.execute("SELECT * FROM rule_versions ORDER BY version ASC").fetchall()
            return [self._row_to_snapshot(row) for row in rows]

    def publish_rule_version(
        self,
        rules: Iterable[dict[str, Any]],
        expected_version: int,
        operator: str = "nursery-admin",
        note: str = "policy update",
    ) -> RulePublishResult:
        """Atomically publish a new rule version under optimistic locking and broadcast invalidation."""
        rules_list = self._canonicalize_rules(rules)
        now_iso = _utc_now_iso()

        with self._db.immediate_transaction() as conn:
            ptr = conn.execute(
                "SELECT active_version, active_config_hash FROM rule_active_pointer WHERE singleton_id = 1"
            ).fetchone()
            current_ver = int(ptr["active_version"]) if ptr is not None else 0
            old_hash = str(ptr["active_config_hash"]) if ptr is not None else "unseeded"

            if current_ver != expected_version:
                raise WalConcurrencyConflict(
                    expected_version=expected_version,
                    actual_version=current_ver,
                    detail="publish_rule_version rejected stale rule revision",
                )

            new_ver = current_ver + 1
            new_hash = canonical_json_hash(
                {"version": new_ver, "rules": rules_list, "note": note}
            )[:16]
            conn.execute(
                """
                INSERT INTO rule_versions
                    (version, config_hash, rules_json, operator, note, source_version, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_ver,
                    new_hash,
                    json.dumps(rules_list, ensure_ascii=False),
                    operator,
                    note,
                    None,
                    now_iso,
                ),
            )
            if ptr is None:
                conn.execute(
                    """
                    INSERT INTO rule_active_pointer (singleton_id, active_version, active_config_hash, updated_at_utc)
                    VALUES (1, ?, ?, ?)
                    """,
                    (new_ver, new_hash, now_iso),
                )
            else:
                conn.execute(
                    """
                    UPDATE rule_active_pointer
                    SET active_version = ?, active_config_hash = ?, updated_at_utc = ?
                    WHERE singleton_id = 1
                    """,
                    (new_ver, new_hash, now_iso),
                )

        snapshot = RuleVersionSnapshot(
            version=new_ver,
            config_hash=new_hash,
            rules=tuple(rules_list),
            operator=operator,
            note=note,
            source_version=None,
            created_at_utc=now_iso,
        )
        invalidations = self._broadcast_invalidation(new_ver, old_hash, new_hash, now_iso)
        return RulePublishResult(
            action="PUBLISH",
            snapshot=snapshot,
            previous_version=current_ver,
            previous_config_hash=old_hash,
            invalidated_modules=invalidations,
        )

    def rollback_to_version(
        self,
        target_version: int,
        expected_version: int,
        operator: str = "nursery-admin",
        note: str = "",
    ) -> RulePublishResult:
        """Roll back rules monotonically by publishing a new version carrying target_version's payload."""
        now_iso = _utc_now_iso()
        with self._db.immediate_transaction() as conn:
            ptr = conn.execute(
                "SELECT active_version, active_config_hash FROM rule_active_pointer WHERE singleton_id = 1"
            ).fetchone()
            if ptr is None:
                raise LookupError("Cannot rollback an unseeded rule hub")
            current_ver = int(ptr["active_version"])
            old_hash = str(ptr["active_config_hash"])
            if current_ver != expected_version:
                raise WalConcurrencyConflict(
                    expected_version=expected_version,
                    actual_version=current_ver,
                    detail="rollback_to_version rejected stale rule revision",
                )

            target_row = conn.execute(
                "SELECT * FROM rule_versions WHERE version = ?",
                (target_version,),
            ).fetchone()
            if target_row is None:
                raise LookupError(f"Target rollback version {target_version} does not exist")

            rules_list = json.loads(target_row["rules_json"])
            new_ver = current_ver + 1
            eff_note = note or f"rollback to version {target_version}"
            new_hash = canonical_json_hash(
                {"version": new_ver, "rules": rules_list, "rollback_from": target_version}
            )[:16]
            conn.execute(
                """
                INSERT INTO rule_versions
                    (version, config_hash, rules_json, operator, note, source_version, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_ver,
                    new_hash,
                    json.dumps(rules_list, ensure_ascii=False),
                    operator,
                    eff_note,
                    target_version,
                    now_iso,
                ),
            )
            conn.execute(
                """
                UPDATE rule_active_pointer
                SET active_version = ?, active_config_hash = ?, updated_at_utc = ?
                WHERE singleton_id = 1
                """,
                (new_ver, new_hash, now_iso),
            )

        snapshot = RuleVersionSnapshot(
            version=new_ver,
            config_hash=new_hash,
            rules=tuple(rules_list),
            operator=operator,
            note=eff_note,
            source_version=target_version,
            created_at_utc=now_iso,
        )
        invalidations = self._broadcast_invalidation(new_ver, old_hash, new_hash, now_iso)
        return RulePublishResult(
            action="ROLLBACK",
            snapshot=snapshot,
            previous_version=current_ver,
            previous_config_hash=old_hash,
            invalidated_modules=invalidations,
        )

    def _broadcast_invalidation(
        self,
        version: int,
        old_hash: str,
        new_hash: str,
        recorded_at_utc: str,
    ) -> tuple[RuleInvalidationRecord, ...]:
        records: list[RuleInvalidationRecord] = []
        for module_name in sorted(self._subscribers):
            subscriber = self._subscribers[module_name]
            subscriber.invalidate_cache(new_hash)
            records.append(
                RuleInvalidationRecord(
                    target_module=module_name,
                    old_config_hash=old_hash,
                    new_config_hash=new_hash,
                    version=version,
                    status="INVALIDATED",
                )
            )
        if records:
            with self._db.immediate_transaction() as conn:
                for rec in records:
                    conn.execute(
                        """
                        INSERT INTO rule_invalidation_audit
                            (version, old_config_hash, new_config_hash, target_module, status, recorded_at_utc)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            rec.version,
                            rec.old_config_hash,
                            rec.new_config_hash,
                            rec.target_module,
                            rec.status,
                            recorded_at_utc,
                        ),
                    )
        return tuple(records)

    def _canonicalize_rules(self, rules: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        copied = [dict(r) for r in rules]
        copied.sort(key=lambda r: (-int(r.get("priority", 10)), str(r.get("rule_id", ""))))
        return copied

    def _row_to_snapshot(self, row: Any) -> RuleVersionSnapshot:
        return RuleVersionSnapshot(
            version=int(row["version"]),
            config_hash=str(row["config_hash"]),
            rules=tuple(json.loads(row["rules_json"])),
            operator=str(row["operator"]),
            note=str(row["note"]),
            source_version=int(row["source_version"]) if row["source_version"] is not None else None,
            created_at_utc=str(row["created_at_utc"]),
        )
