"""End-to-end orchestrator wiring all eight independent orchid recall and fulfillment modules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .bench_quota_mixer import BenchQuotaMixerService, LotPickCandidate
from .flask_query_intake import FlaskQueryIntakeService, FlaskQueryRequest
from .flask_recall_eval import FlaskRecallEvalService, InterceptionCase, QueryEvalCase
from .frost_quarantine_gate import FrostQuarantineGateService, GateCheckInput, QuarantineFrostRule
from .nursery_multi_recall import ChannelFusionWeights, FlaskLotRecord, NurseryMultiRecallService
from .orchid_dispatch_log import DispatchRecordRequest, OrchidDispatchLogService
from .orchid_ips_calibrator import CalibrationConfig, IpsCandidateInput, OrchidIpsCalibratorService
from .quarantine_rule_hub import QuarantineRuleHubService


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


class OrchidRecallOrchestrator:
    """Coordinates query normalization, multi-channel recall, gating, calibration, quota, and audit."""

    def __init__(
        self,
        db_path: str | Path,
        policy_path: str | Path | None = None,
        catalog_path: str | Path | None = None,
    ) -> None:
        repo_root = _default_repo_root()
        self.policy_path = Path(policy_path) if policy_path else repo_root / "configs" / "nursery_policy.json"
        self.catalog_path = Path(catalog_path) if catalog_path else repo_root / "configs" / "orchid_catalog.json"

        self.policy = json.loads(self.policy_path.read_text(encoding="utf-8"))
        catalog_doc = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        self.lots = [FlaskLotRecord.from_dict(item) for item in catalog_doc.get("lots", ())]

        self.rule_hub = QuarantineRuleHubService(db_path)
        initial_rules = self.policy.get("quarantine_and_frost_rules", ())
        active_snapshot = self.rule_hub.ensure_seeded(initial_rules)

        self.query_intake = FlaskQueryIntakeService()
        self.multi_recall = NurseryMultiRecallService(
            self.lots,
            weights=ChannelFusionWeights.from_dict(self.policy.get("recall", {})),
        )
        self.frost_gate = FrostQuarantineGateService(
            rules=[QuarantineFrostRule.from_dict(r) for r in active_snapshot.rules],
            config_hash=active_snapshot.config_hash,
            rule_loader=lambda: [
                QuarantineFrostRule.from_dict(r) for r in self.rule_hub.get_active_snapshot().rules
            ],
        )
        self.ips_calibrator = OrchidIpsCalibratorService(
            config=CalibrationConfig.from_dict(self.policy.get("ips_calibration", {})),
            config_hash=active_snapshot.config_hash,
        )
        self.quota_mixer = BenchQuotaMixerService()
        self.dispatch_log = OrchidDispatchLogService(
            db_path=db_path,
            config_hash=active_snapshot.config_hash,
        )
        self.recall_eval = FlaskRecallEvalService()

        self.rule_hub.bind_downstream_services(
            frost_gate=self.frost_gate,
            ips_calibrator=self.ips_calibrator,
            dispatch_log=self.dispatch_log,
        )

    def run_pipeline(
        self,
        raw_request: dict[str, Any] | FlaskQueryRequest,
        top_k: int | None = None,
        fusion_mode: str | None = None,
        record_ledger: bool = True,
    ) -> dict[str, Any]:
        """Execute the full recall-to-dispatch workflow for one buyer flask inquiry."""
        req = (
            raw_request
            if isinstance(raw_request, FlaskQueryRequest)
            else FlaskQueryRequest.from_dict(raw_request)
        )
        norm_query = self.query_intake.normalize(req)

        recall_cfg = self.policy.get("recall", {})
        eff_top_k = top_k if top_k is not None else int(recall_cfg.get("top_k", 12))
        recall_result = self.multi_recall.recall(
            norm_query,
            top_k=eff_top_k,
            fusion_mode=fusion_mode,
        )

        # Gate every recalled candidate for frost-wave and quarantine embargo compliance
        gate_inputs = [
            GateCheckInput(
                lot_id=cand.lot.lot_id,
                genus=cand.lot.genus,
                origin_region=cand.lot.origin_region,
                destination_region=norm_query.destination_region,
                forecast_temp_c=norm_query.forecast_temp_c,
                shelf_days_left=cand.lot.shelf_days_left,
                lot_min_safe_temp_c=cand.lot.min_safe_temp_c,
                heated_pack=norm_query.heated_pack,
                check_time_utc=norm_query.timestamp_utc,
            )
            for cand in recall_result.candidates
        ]
        gate_decisions = {dec.lot_id: dec for dec in self.frost_gate.arbitrate_batch(gate_inputs)}

        # Run IPS calibration & Helmholtz OOD gate over the recalled candidate pool
        ips_inputs = [
            IpsCandidateInput(
                lot_id=cand.lot.lot_id,
                fused_score=cand.fused_score,
                exposure_pos=cand.lot.exposure_pos,
                historical_cvr=cand.lot.historical_cvr,
                bm25_raw=cand.bm25_raw,
            )
            for cand in recall_result.candidates
        ]
        calibration_result = self.ips_calibrator.calibrate_and_score(ips_inputs)
        cal_lookup = {c.lot_id: c for c in calibration_result.candidates}

        is_ood_or_empty = calibration_result.is_ood or norm_query.is_empty_query
        dispatchable_picks: list[LotPickCandidate] = []
        blocked_items: list[dict[str, Any]] = []

        for cand in recall_result.candidates:
            dec = gate_decisions[cand.lot.lot_id]
            cal = cal_lookup.get(cand.lot.lot_id)
            if not dec.is_dispatchable:
                blocked_items.append(
                    {
                        "lot_id": cand.lot.lot_id,
                        "cultivar": cand.lot.cultivar,
                        "bench_zone": cand.lot.bench_zone,
                        "verdict": dec.verdict,
                        "reason_code": dec.reason_code,
                        "reason_detail": dec.reason_detail,
                        "winning_rule_id": dec.winning_rule_id,
                    }
                )
            elif is_ood_or_empty:
                reason_code = (
                    "EMPTY_QUERY_REJECTED"
                    if norm_query.is_empty_query
                    else (calibration_result.rejection_reason or "OOD_REJECTED")
                )
                blocked_items.append(
                    {
                        "lot_id": cand.lot.lot_id,
                        "cultivar": cand.lot.cultivar,
                        "bench_zone": cand.lot.bench_zone,
                        "verdict": "REJECTED_OOD",
                        "reason_code": reason_code,
                        "reason_detail": f"Helmholtz free energy={calibration_result.free_energy:.4f}",
                        "winning_rule_id": "HELMHOLTZ_OOD_GATE",
                    }
                )
            else:
                dispatchable_picks.append(
                    LotPickCandidate(
                        lot_id=cand.lot.lot_id,
                        bench_zone=cand.lot.bench_zone,
                        cultivar=cand.lot.cultivar,
                        available_flasks=cand.lot.available_flasks,
                        calibrated_score=cal.calibrated_prob if cal else cand.fused_score,
                    )
                )

        quota_cfg = self.policy.get("bench_quota", {})
        quota_result = self.quota_mixer.allocate_dispatch_pool(
            requested_total=norm_query.requested_flasks,
            bench_weights=quota_cfg.get("bench_weights", {}),
            candidates=dispatchable_picks,
            bench_caps_override=quota_cfg.get("bench_caps"),
        )

        active_hash = self.rule_hub.get_active_snapshot().config_hash
        ledger_requests: list[DispatchRecordRequest] = []
        lot_lookup = {lot.lot_id: lot for lot in self.lots}

        for pick in quota_result.lot_picks:
            dec = gate_decisions[pick.lot_id]
            ledger_requests.append(
                DispatchRecordRequest(
                    query_id=norm_query.query_id,
                    lot_id=pick.lot_id,
                    cultivar=pick.cultivar,
                    bench_zone=pick.bench_zone,
                    decision_status=dec.verdict,
                    flasks_allocated=pick.picked_flasks,
                    reason_code=dec.reason_code,
                    reason_detail=dec.reason_detail,
                    config_hash=active_hash,
                )
            )
        for blk in blocked_items:
            lot = lot_lookup[blk["lot_id"]]
            ledger_requests.append(
                DispatchRecordRequest(
                    query_id=norm_query.query_id,
                    lot_id=lot.lot_id,
                    cultivar=lot.cultivar,
                    bench_zone=lot.bench_zone,
                    decision_status=blk["verdict"],
                    flasks_allocated=0,
                    reason_code=blk["reason_code"],
                    reason_detail=blk["reason_detail"],
                    config_hash=active_hash,
                )
            )

        recorded_entries = (
            self.dispatch_log.append_entries(ledger_requests) if record_ledger else []
        )

        return {
            "query_id": norm_query.query_id,
            "config_hash": active_hash,
            "normalized_query": norm_query.to_dict(),
            "recall": recall_result.to_dict(),
            "calibration": calibration_result.to_dict(),
            "gate_decisions": [gate_decisions[c.lot.lot_id].to_dict() for c in recall_result.candidates],
            "quota_plan": quota_result.to_dict(),
            "blocked_lots": blocked_items,
            "ledger_entries_recorded": len(recorded_entries),
        }

    def publish_rules(
        self,
        rules: list[dict[str, Any]],
        expected_version: int,
        operator: str = "nursery-admin",
        note: str = "policy update",
    ) -> dict[str, Any]:
        """Publish a new rule revision and propagate cache invalidations across downstream modules."""
        result = self.rule_hub.publish_rule_version(
            rules=rules,
            expected_version=expected_version,
            operator=operator,
            note=note,
        )
        return result.to_dict()

    def rollback_rules(
        self,
        target_version: int,
        expected_version: int,
        operator: str = "nursery-admin",
        note: str = "",
    ) -> dict[str, Any]:
        """Roll back to a prior rule revision and propagate cache invalidations."""
        result = self.rule_hub.rollback_to_version(
            target_version=target_version,
            expected_version=expected_version,
            operator=operator,
            note=note,
        )
        return result.to_dict()

    def evaluate_benchmark(self, benchmark_payload: dict[str, Any]) -> dict[str, Any]:
        """Run offline retrieval and interception evaluation over a benchmark dictionary."""
        k = int(benchmark_payload.get("k", 5))
        queries = [QueryEvalCase.from_dict(q) for q in benchmark_payload.get("queries", ())]
        ic_cases = [
            InterceptionCase.from_dict(c) for c in benchmark_payload.get("interception_cases", ())
        ]
        summary = self.recall_eval.evaluate_batch(queries, interception_cases=ic_cases, k=k)
        return summary.to_dict()
