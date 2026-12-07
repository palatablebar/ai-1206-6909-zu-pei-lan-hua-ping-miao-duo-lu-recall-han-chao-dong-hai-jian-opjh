"""Unit tests for orchid_dispatch_log hash chain, cache invalidation, and atomic JSON export."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orchid_flask_recall.orchid_dispatch_log import (
    DispatchRecordRequest,
    OrchidDispatchLogService,
    atomic_write_json,
)


class TestOrchidDispatchLog(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp_dir.name)
        self.db_path = self.tmp_path / "dispatch.sqlite3"
        self.log = OrchidDispatchLogService(self.db_path, config_hash="log-v1")

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_append_entries_builds_valid_sha256_hash_chain(self) -> None:
        reqs = [
            DispatchRecordRequest("Q1", "LOT-A", "V3", "BENCH_A_WARM", "RELEASE", 20, "BASELINE_CLEAR", "ok", "log-v1"),
            DispatchRecordRequest("Q1", "LOT-B", "粉冠军", "BENCH_A_WARM", "BLOCK_QUARANTINE", 0, "QUARANTINE_ZONE_EMBARGO", "ban", "log-v1"),
        ]
        created = self.log.append_entries(reqs)
        self.assertEqual(len(created), 2)
        self.assertEqual(created[1].prev_digest, created[0].entry_digest)

        verify = self.log.verify_chain()
        self.assertTrue(verify.valid)
        self.assertEqual(verify.checked_entries, 2)

    def test_tampering_persisted_row_is_detected_by_verify_chain(self) -> None:
        self.log.append_entries(
            [DispatchRecordRequest("Q2", "LOT-C", "雪山", "BENCH_C_ALPINE", "RELEASE", 15, "OK", "ok", "log-v1")]
        )
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute("UPDATE dispatch_ledger SET flasks_allocated = 999 WHERE seq_id = 1")
            conn.commit()

        verify = self.log.verify_chain()
        self.assertFalse(verify.valid)
        self.assertEqual(verify.broken_seq_id, 1)
        self.assertEqual(verify.reason, "ENTRY_DIGEST_TAMPERED")

    def test_atomic_json_export_writes_valid_manifest_and_leaves_no_temp_files(self) -> None:
        self.log.append_entries(
            [DispatchRecordRequest("Q3", "LOT-A", "V3", "BENCH_A_WARM", "RELEASE", 12, "OK", "ok", "log-v1")]
        )
        out_file = self.tmp_path / "exports" / "manifest.json"
        receipt = self.log.export_manifest_json(out_file)

        self.assertTrue(out_file.is_file())
        self.assertEqual(receipt["entry_count"], 1)
        self.assertTrue(receipt["chain_valid"])
        loaded = json.loads(out_file.read_text(encoding="utf-8"))
        self.assertEqual(loaded["summary"]["total_released_flasks"], 12)
        leftover_tmps = list(out_file.parent.glob("*.tmp"))
        self.assertEqual(leftover_tmps, [])

    def test_atomic_write_preserves_existing_file_when_replace_fails(self) -> None:
        target = self.tmp_path / "keep.json"
        atomic_write_json(target, {"version": 1})

        with mock.patch("orchid_flask_recall.orchid_dispatch_log.service.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                atomic_write_json(target, {"version": 2})

        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"version": 1})
        self.assertEqual(list(self.tmp_path.glob("*.tmp")), [])

    def test_non_directory_parent_path_fails_cleanly_under_any_uid(self) -> None:
        blocker_file = self.tmp_path / "not_a_dir"
        blocker_file.write_text("blocker", encoding="utf-8")
        with self.assertRaises(OSError):
            atomic_write_json(blocker_file / "nested.json", {"bad": True})

    def test_summary_cache_hits_and_invalidates_on_config_hash_update(self) -> None:
        self.log.append_entries(
            [
                DispatchRecordRequest("Q4", "LOT-1", "V3", "BENCH_A", "RELEASE", 10, "OK", "ok", "log-v1"),
                DispatchRecordRequest("Q4", "LOT-2", "红贵妃", "BENCH_C", "BLOCK_QUARANTINE", 0, "BAN", "ban", "log-v1"),
            ]
        )
        s1 = self.log.get_summary()
        s2 = self.log.get_summary()
        self.assertFalse(s1.from_cache)
        self.assertTrue(s2.from_cache)
        self.assertEqual(s1.released_count, 1)
        self.assertEqual(s1.blocked_count, 1)

        self.log.invalidate_cache("log-v2")
        s3 = self.log.get_summary()
        self.assertFalse(s3.from_cache)
        self.assertEqual(s3.config_hash, "log-v2")
        self.assertEqual(self.log.invalidation_count, 1)


if __name__ == "__main__":
    unittest.main()
