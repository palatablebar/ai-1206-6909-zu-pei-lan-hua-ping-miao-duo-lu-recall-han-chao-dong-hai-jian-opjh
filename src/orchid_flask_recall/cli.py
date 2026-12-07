"""Command-line interface for orchid_flask_recall demo, degraded checks, search, rules, and eval."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .api_handler import run_server
from .flask_recall_eval import InterceptionCase
from .frost_quarantine_gate import GateCheckInput, QuarantineFrostRule
from .orchid_ips_calibrator import helmholtz_free_energy, stable_logsumexp, stable_softmax
from .recall_flow import OrchidRecallOrchestrator
from .wal_vault import WalConcurrencyConflict


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _run_demo(db_path: Path, export_path: Path) -> dict[str, Any]:
    root = _repo_root()
    orch = OrchidRecallOrchestrator(db_path=db_path)
    queries_doc = json.loads((root / "sample_data" / "flask_queries_dirty.json").read_text(encoding="utf-8"))
    eval_doc = json.loads((root / "sample_data" / "eval_benchmark_mixed.json").read_text(encoding="utf-8"))

    pipeline_runs = [orch.run_pipeline(q, top_k=6) for q in queries_doc.get("queries", ())]

    # Demonstrate rule publication, cross-module cache invalidation, and rollback
    active_snap = orch.rule_hub.get_active_snapshot()
    updated_rules = list(active_snap.rules) + [
        {
            "rule_id": "RULE_DEMO_COLD_FLASH",
            "category": "FROST_LOCKDOWN",
            "priority": 70,
            "region_pattern": "EAST_COAST",
            "genus_pattern": "Phalaenopsis",
            "min_safe_temp_c": 12.0,
            "hard_freeze_floor_c": 2.0,
            "min_shelf_days": 10,
            "allow_heated_pack": True,
            "effective_from": "2026-12-01T00:00:00Z",
            "effective_until": "2027-01-15T00:00:00Z",
            "reason": "Demo cold-wave east coast flash advisory",
        }
    ]
    pub = orch.publish_rules(
        rules=updated_rules,
        expected_version=active_snap.version,
        operator="cli-demo",
        note="add east coast cold flash rule",
    )
    rb = orch.rollback_rules(
        target_version=active_snap.version,
        expected_version=pub["snapshot"]["version"],
        operator="cli-demo",
        note="restore baseline policy",
    )

    eval_summary = orch.evaluate_benchmark(eval_doc)
    export_receipt = orch.dispatch_log.export_manifest_json(export_path)
    chain_check = orch.dispatch_log.verify_chain().to_dict()

    return {
        "mode": "demo",
        "queries_processed": len(pipeline_runs),
        "sample_summaries": [
            {
                "query_id": r["query_id"],
                "cleaned_text": r["normalized_query"]["cleaned_text"],
                "defaults_applied": r["normalized_query"]["defaults_applied"],
                "is_ood": r["calibration"]["is_ood"],
                "allocated_flasks": r["quota_plan"]["allocated_total"],
                "blocked_count": len(r["blocked_lots"]),
            }
            for r in pipeline_runs
        ],
        "rule_publish_version": pub["snapshot"]["version"],
        "rule_rollback_version": rb["snapshot"]["version"],
        "invalidated_modules": [m["target_module"] for m in pub["invalidated_modules"]],
        "eval_summary": eval_summary,
        "export_receipt": export_receipt,
        "chain_verification": chain_check,
    }


def _run_degraded(db_path: Path) -> dict[str, Any]:
    root = _repo_root()
    orch = OrchidRecallOrchestrator(db_path=db_path)
    dirty_rules_doc = json.loads(
        (root / "sample_data" / "quarantine_frost_rules_dirty.json").read_text(encoding="utf-8")
    )
    eval_doc = json.loads((root / "sample_data" / "eval_benchmark_mixed.json").read_text(encoding="utf-8"))

    # 1. Extreme logits numerical stability
    extreme_logits = [500.0, 498.5, -500.0]
    lse = stable_logsumexp(extreme_logits)
    probs = stable_softmax(extreme_logits)
    ood_energy = helmholtz_free_energy([0.1, 0.05, -0.1, 0.0], temperature=1.15)

    # 2. Shuffled rule permutation invariance
    shuffled_rules = [QuarantineFrostRule.from_dict(r) for r in dirty_rules_doc["rules_shuffled"]]
    reversed_rules = list(reversed(shuffled_rules))
    gate_a = type(orch.frost_gate)(rules=shuffled_rules, config_hash="perm-a")
    gate_b = type(orch.frost_gate)(rules=reversed_rules, config_hash="perm-b")
    cands = [GateCheckInput.from_dict(c) for c in dirty_rules_doc["conflict_candidates"]]
    verdicts_a = [d.verdict for d in gate_a.arbitrate_batch(cands)]
    verdicts_b = [d.verdict for d in gate_b.arbitrate_batch(cands)]

    # 3. Stale optimistic-lock rejection
    snap = orch.rule_hub.get_active_snapshot()
    stale_rejected = False
    try:
        orch.publish_rules(list(snap.rules), expected_version=snap.version - 1, operator="stale-worker")
    except WalConcurrencyConflict:
        stale_rejected = True

    # 4. OOD noise query rejection + empty-relevant/all-negative eval safety
    ood_run = orch.run_pipeline(
        {
            "query_id": "Q-DEGRADED-OOD",
            "raw_text": "\ufeff不锈钢保温杯 ５００ｍｌ\u200b",
            "destination_region": "EAST_COAST",
            "forecast_temp_c": 16.0,
            "requested_flasks": 25,
        }
    )
    all_neg_metrics = orch.recall_eval.evaluate_interception(
        [InterceptionCase.from_dict(c) for c in eval_doc["all_negative_interception_bucket"]]
    )
    eval_summary = orch.evaluate_benchmark(eval_doc)

    return {
        "mode": "degraded",
        "extreme_logsumexp": round(lse, 6),
        "extreme_probs_sum": round(sum(probs), 8),
        "ood_free_energy": round(ood_energy, 6),
        "ood_query_rejected": ood_run["calibration"]["is_ood"],
        "ood_allocated_flasks": ood_run["quota_plan"]["allocated_total"],
        "rule_order_invariant": verdicts_a == verdicts_b,
        "verdicts": verdicts_a,
        "stale_optimistic_lock_rejected": stale_rejected,
        "all_negative_bucket_status": all_neg_metrics.status_code,
        "eval_empty_relevant_count": eval_summary["empty_relevant_queries"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="orchid-flask-recall", description="Orchid tissue-culture flask recall CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run full sample_data demo workflow")
    p_demo.add_argument("--db-path", default="")
    p_demo.add_argument("--export-path", default="")

    p_deg = sub.add_parser("degraded", help="Run dirty-input and edge-case degraded verification")
    p_deg.add_argument("--db-path", default="")

    p_search = sub.add_parser("search", help="Run single flask query pipeline")
    p_search.add_argument("--query", required=True)
    p_search.add_argument("--region", default="EAST_COAST")
    p_search.add_argument("--temp", type=float, default=16.0)
    p_search.add_argument("--flasks", type=int, default=30)
    p_search.add_argument("--heated-pack", action="store_true")
    p_search.add_argument("--fusion-mode", choices=("rrf", "quantile"), default="rrf")
    p_search.add_argument("--db-path", default="")

    p_eval = sub.add_parser("eval", help="Run offline benchmark evaluation JSON")
    p_eval.add_argument("--benchmark-file", default=str(_repo_root() / "sample_data" / "eval_benchmark_mixed.json"))
    p_eval.add_argument("--db-path", default="")

    p_srv = sub.add_parser("serve", help="Start HTTP API server")
    p_srv.add_argument("--host", default="0.0.0.0")
    p_srv.add_argument("--port", type=int, default=8000)
    p_srv.add_argument("--db-path", default=os.environ.get("ORCHID_DB_PATH", "/tmp/orchid_flask_recall.sqlite3"))

    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="orchid_cli_") as tmp_dir:
        tmp = Path(tmp_dir)
        if args.command == "demo":
            db_path = Path(args.db_path) if args.db_path else tmp / "demo.sqlite3"
            export_path = Path(args.export_path) if args.export_path else tmp / "dispatch_manifest.json"
            print(json.dumps(_run_demo(db_path, export_path), ensure_ascii=False, indent=2))
            return 0

        if args.command == "degraded":
            db_path = Path(args.db_path) if args.db_path else tmp / "degraded.sqlite3"
            print(json.dumps(_run_degraded(db_path), ensure_ascii=False, indent=2))
            return 0

        if args.command == "search":
            db_path = Path(args.db_path) if args.db_path else tmp / "search.sqlite3"
            orch = OrchidRecallOrchestrator(db_path=db_path)
            result = orch.run_pipeline(
                {
                    "query_id": "Q-CLI",
                    "raw_text": args.query,
                    "destination_region": args.region,
                    "forecast_temp_c": args.temp,
                    "requested_flasks": args.flasks,
                    "heated_pack": args.heated_pack,
                },
                fusion_mode=args.fusion_mode,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "eval":
            db_path = Path(args.db_path) if args.db_path else tmp / "eval.sqlite3"
            orch = OrchidRecallOrchestrator(db_path=db_path)
            payload = json.loads(Path(args.benchmark_file).read_text(encoding="utf-8"))
            print(json.dumps(orch.evaluate_benchmark(payload), ensure_ascii=False, indent=2))
            return 0

        if args.command == "serve":
            run_server(host=args.host, port=args.port, db_path=args.db_path)
            return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
