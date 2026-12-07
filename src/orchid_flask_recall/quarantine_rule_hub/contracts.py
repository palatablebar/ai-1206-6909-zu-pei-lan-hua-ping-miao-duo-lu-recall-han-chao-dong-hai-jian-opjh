"""Data contracts for versioned quarantine/frost rule snapshots and broadcast invalidation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class InvalidationSubscriber(Protocol):
    """Protocol implemented by downstream services that maintain config_hash-bound caches."""

    def invalidate_cache(self, new_config_hash: str) -> None:
        ...


@dataclass(frozen=True)
class RuleVersionSnapshot:
    """Immutable persisted snapshot of a frost and quarantine rule version."""

    version: int
    config_hash: str
    rules: tuple[dict[str, Any], ...]
    operator: str
    note: str
    source_version: int | None
    created_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "config_hash": self.config_hash,
            "rule_count": len(self.rules),
            "rules": list(self.rules),
            "operator": self.operator,
            "note": self.note,
            "source_version": self.source_version,
            "created_at_utc": self.created_at_utc,
        }


@dataclass(frozen=True)
class RuleInvalidationRecord:
    """Audit record confirming cache invalidation broadcast to a downstream module."""

    target_module: str
    old_config_hash: str
    new_config_hash: str
    version: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_module": self.target_module,
            "old_config_hash": self.old_config_hash,
            "new_config_hash": self.new_config_hash,
            "version": self.version,
            "status": self.status,
        }


@dataclass(frozen=True)
class RulePublishResult:
    """Outcome of publishing or rolling back a frost/quarantine rule version."""

    action: str
    snapshot: RuleVersionSnapshot
    previous_version: int
    previous_config_hash: str
    invalidated_modules: tuple[RuleInvalidationRecord, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "snapshot": self.snapshot.to_dict(),
            "previous_version": self.previous_version,
            "previous_config_hash": self.previous_config_hash,
            "invalidated_modules": [item.to_dict() for item in self.invalidated_modules],
        }
