"""End-to-end integration tests across all 8 modules, CLI, and HTTP API server."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from orchid_flask_recall import OrchidRecallOrchestrator
from orchid_flask_recall.api_handler import OrchidApiServer
from orchid_flask_recall.cli import main as cli_main

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestEndToEndOrchidPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp_dir.name)
        self.db_path = self.tmp_path / "e2e.sqlite3"
        self.orch = OrchidRecallOrchestrator(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_dirty_sample_queries_end_to_end_dispatch_and_quarantine_block(self) -> None:
        queries_doc = json.loads((REPO_ROOT / "sample_data" / "flask_queries_dirty.json").read_text(encoding="utf-8"))
        runs = [self.orch.run_pipeline(q, top_k=6) for q in queries_doc["queries"]]

        by_id = {r["query_id"]: r for r in runs}
        # Q-001 (V3 warm east coast) should allocate full 30 flasks
        self.assertEqual(by_id["Q-001"]["quota_plan"]["allocated_total"], 30)
        self.assertEqual(by_id["Q-001"]["quota_plan"]["conservation_drift"], 0)
        self.assertFalse(by_id["Q-001"]["calibration"]["is_ood"])

        # Q-003 (QUAR_ZONE_YN_WEST Cymbidium) must block LOT-CYMB-VIRUS-F3-07
        blocked_ids_q3 = {b["lot_id"]: b["verdict"] for b in by_id["Q-003"]["blocked_lots"]}
        self.assertEqual(blocked_ids_q3.get("LOT-CYMB-VIRUS-F3-07"), "BLOCK_QUARANTINE")

        # Q-005 (out-of-domain thermos bottle) must trigger Helmholtz OOD rejection and allocate 0 flasks
        self.assertTrue(by_id["Q-005"]["calibration"]["is_ood"])
        self.assertEqual(by_id["Q-005"]["quota_plan"]["allocated_total"], 0)

        chain = self.orch.dispatch_log.verify_chain()
        self.assertTrue(chain.valid)

    def test_cross_three_module_cache_invalidation_on_publish_and_rollback(self) -> None:
        initial_snap = self.orch.rule_hub.get_active_snapshot()

        # Populate caches in all three downstream modules
        self.orch.run_pipeline(
            {
                "query_id": "Q-CACHE-1",
                "raw_text": "大白花蝴蝶兰V3 1/2MS",
                "destination_region": "EAST_COAST",
                "forecast_temp_c": 14.0,
                "requested_flasks": 25,
            }
        )
        self.orch.dispatch_log.get_summary()
        self.assertGreater(self.orch.frost_gate.cache_stats()["entries"], 0)
        self.assertGreater(self.orch.ips_calibrator.cache_stats()["entries"], 0)
        self.assertGreater(self.orch.dispatch_log.cache_stats()["entries"], 0)

        # Publish stricter rule blocking EAST_COAST Phalaenopsis below 16C
        new_rules = list(initial_snap.rules) + [
            {
                "rule_id": "RULE_EAST_FLASH_FREEZE",
                "category": "FROST_LOCKDOWN",
                "priority": 70,
                "region_pattern": "EAST_COAST",
                "genus_pattern": "Phalaenopsis",
                "min_safe_temp_c": 16.0,
                "hard_freeze_floor_c": 2.0,
                "min_shelf_days": 10,
                "allow_heated_pack": False,
                "effective_from": "2026-12-01T00:00:00Z",
                "effective_until": "2027-01-01T00:00:00Z",
                "reason": "East coast frost emergency",
            }
        ]
        pub = self.orch.publish_rules(new_rules, expected_version=initial_snap.version, operator="e2e")
        new_hash = pub["snapshot"]["config_hash"]

        self.assertEqual(self.orch.frost_gate.cache_stats()["entries"], 0)
        self.assertEqual(self.orch.ips_calibrator.cache_stats()["entries"], 0)
        self.assertEqual(self.orch.dispatch_log.cache_stats()["entries"], 0)
        self.assertEqual(self.orch.frost_gate.config_hash, new_hash)
        self.assertEqual(self.orch.ips_calibrator.config_hash, new_hash)
        self.assertEqual(self.orch.dispatch_log.config_hash, new_hash)

        # Re-evaluating the same query now reflects the newly published frost rule
        r2 = self.orch.run_pipeline(
            {
                "query_id": "Q-CACHE-2",
                "raw_text": "大白花蝴蝶兰V3 1/2MS",
                "destination_region": "EAST_COAST",
                "forecast_temp_c": 14.0,
                "requested_flasks": 25,
            }
        )
        v3_blocked = [b for b in r2["blocked_lots"] if b["lot_id"] == "LOT-PHAL-V3-F3-01"]
        self.assertEqual(len(v3_blocked), 1)
        self.assertEqual(v3_blocked[0]["verdict"], "HOLD_FROST")

        # Rollback restores v1 behavior and increments invalidations again
        rb = self.orch.rollback_rules(target_version=1, expected_version=pub["snapshot"]["version"], operator="e2e")
        self.assertEqual(rb["snapshot"]["version"], 3)
        self.assertEqual(self.orch.frost_gate.invalidation_count, 2)

    def test_http_api_routes_pipeline_publish_conflict_and_atomic_export(self) -> None:
        export_dir = self.tmp_path / "api_exports"
        server = OrchidApiServer(("127.0.0.1", 0), orchestrator=self.orch, export_dir=export_dir)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"

        try:
            with urllib.request.urlopen(f"{base}/healthz", timeout=3) as resp:
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")

            with urllib.request.urlopen(f"{base}/routes", timeout=3) as resp:
                routes = json.loads(resp.read().decode("utf-8"))
                self.assertGreaterEqual(len(routes["routes"]), 12)

            req_pipe = urllib.request.Request(
                f"{base}/api/pipeline/run",
                data=json.dumps({"query_id": "HTTP-Q1", "raw_text": "雪山 大花蕙兰", "requested_flasks": 18}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_pipe, timeout=3) as resp:
                pipe_res = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(pipe_res["quota_plan"]["allocated_total"], 18)

            # Stale publish via HTTP returns 409 Conflict
            req_conflict = urllib.request.Request(
                f"{base}/api/rules/publish",
                data=json.dumps({"rules": [], "expected_version": 999}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_conflict, timeout=3)
            self.assertEqual(ctx.exception.code, 409)

            req_export = urllib.request.Request(
                f"{base}/api/dispatch/export",
                data=json.dumps({"filename": "http_manifest.json"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_export, timeout=3) as resp:
                exp_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(Path(exp_res["output_path"]).is_file())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_cli_demo_and_degraded_modes_execute_cleanly(self) -> None:
        demo_db = self.tmp_path / "cli_demo.sqlite3"
        demo_export = self.tmp_path / "cli_export.json"
        rc_demo = cli_main(["demo", "--db-path", str(demo_db), "--export-path", str(demo_export)])
        self.assertEqual(rc_demo, 0)
        self.assertTrue(demo_export.is_file())

        deg_db = self.tmp_path / "cli_deg.sqlite3"
        rc_deg = cli_main(["degraded", "--db-path", str(deg_db)])
        self.assertEqual(rc_deg, 0)

    def test_cli_search_and_eval_subcommands(self) -> None:
        rc_search = cli_main(
            [
                "search",
                "--query",
                "大辣椒 蝴蝶兰",
                "--region",
                "NORTH_COLD",
                "--temp",
                "5.0",
                "--flasks",
                "20",
                "--heated-pack",
                "--db-path",
                str(self.tmp_path / "cli_search.sqlite3"),
            ]
        )
        self.assertEqual(rc_search, 0)

        rc_eval = cli_main(["eval", "--db-path", str(self.tmp_path / "cli_eval.sqlite3")])
        self.assertEqual(rc_eval, 0)

    def test_erwinia_quarantine_lot_never_dispatched_even_with_heated_pack(self) -> None:
        res = self.orch.run_pipeline(
            {
                "query_id": "Q-QUAR-CHECK",
                "raw_text": "粉冠军 粉红 蝴蝶兰 MS",
                "destination_region": "NORTH_COLD",
                "forecast_temp_c": 6.0,
                "requested_flasks": 30,
                "heated_pack": True,
            }
        )
        picked_ids = {p["lot_id"] for p in res["quota_plan"]["lot_picks"]}
        self.assertNotIn("LOT-PHAL-ERWIN-F3-03", picked_ids)
        blocked_map = {b["lot_id"]: b["verdict"] for b in res["blocked_lots"]}
        self.assertEqual(blocked_map.get("LOT-PHAL-ERWIN-F3-03"), "BLOCK_QUARANTINE")


if __name__ == "__main__":
    unittest.main()
