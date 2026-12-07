"""Standard-library ThreadingHTTPServer JSON API for orchid flask recall and fulfillment."""

from __future__ import annotations

import argparse
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .bench_quota_mixer import LotPickCandidate
from .flask_query_intake import FlaskQueryRequest
from .flask_recall_eval import InterceptionCase, QueryEvalCase
from .frost_quarantine_gate import GateCheckInput, QuarantineFrostRule
from .orchid_ips_calibrator import IpsCandidateInput
from .recall_flow import OrchidRecallOrchestrator
from .wal_vault import WalConcurrencyConflict

ROUTE_MANIFEST: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "module": "api_handler", "summary": "Service liveness and active rule version"},
    {"method": "GET", "path": "/routes", "module": "api_handler", "summary": "JSON route directory"},
    {"method": "POST", "path": "/api/query/normalize", "module": "flask_query_intake", "summary": "Normalize and extract orchid flask query parameters"},
    {"method": "POST", "path": "/api/recall/search", "module": "nursery_multi_recall", "summary": "Three-channel recall with scale-invariant RRF/quantile fusion"},
    {"method": "POST", "path": "/api/gate/arbitrate", "module": "frost_quarantine_gate", "summary": "Frost-wave and quarantine embargo priority arbitration"},
    {"method": "POST", "path": "/api/calibrate/score", "module": "orchid_ips_calibrator", "summary": "IPS debiasing, shifted Softmax calibration, and Helmholtz OOD gate"},
    {"method": "POST", "path": "/api/quota/allocate", "module": "bench_quota_mixer", "summary": "Largest Remainder integer bench quota allocation"},
    {"method": "GET", "path": "/api/rules/active", "module": "quarantine_rule_hub", "summary": "Fetch active frost/quarantine rule snapshot and version"},
    {"method": "POST", "path": "/api/rules/publish", "module": "quarantine_rule_hub", "summary": "Publish rule version with WAL optimistic lock and cache invalidation"},
    {"method": "POST", "path": "/api/rules/rollback", "module": "quarantine_rule_hub", "summary": "Roll back rule version and broadcast cache invalidation"},
    {"method": "GET", "path": "/api/dispatch/ledger", "module": "orchid_dispatch_log", "summary": "Query dispatch ledger entries and SHA-256 chain status"},
    {"method": "POST", "path": "/api/dispatch/export", "module": "orchid_dispatch_log", "summary": "Atomically export dispatch manifest JSON via os.replace"},
    {"method": "POST", "path": "/api/eval/offline", "module": "flask_recall_eval", "summary": "Compute Recall@K, NDCG@K, and gate interception metrics"},
    {"method": "POST", "path": "/api/pipeline/run", "module": "recall_flow", "summary": "Execute end-to-end recall, gating, calibration, quota, and ledger flow"},
)


class OrchidApiServer(ThreadingHTTPServer):
    """HTTP server holding shared orchestrator and export directory configuration."""

    def __init__(
        self,
        server_address: tuple[str, int],
        orchestrator: OrchidRecallOrchestrator,
        export_dir: str | Path,
    ) -> None:
        self.orchestrator = orchestrator
        self.export_dir = Path(export_dir)
        super().__init__(server_address, OrchidRequestHandler)


class OrchidRequestHandler(BaseHTTPRequestHandler):
    """Stateless JSON request dispatcher over standard library BaseHTTPRequestHandler."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON request body must be an object")
        return data

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        orch: OrchidRecallOrchestrator = self.server.orchestrator  # type: ignore[attr-defined]
        try:
            if parsed.path == "/healthz":
                snap = orch.rule_hub.get_active_snapshot()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "service": "orchid_flask_recall",
                        "active_version": snap.version,
                        "config_hash": snap.config_hash,
                        "catalog_lots": orch.multi_recall.catalog_size,
                    },
                )
                return

            if parsed.path == "/routes":
                self._send_json(HTTPStatus.OK, {"routes": list(ROUTE_MANIFEST)})
                return

            if parsed.path == "/api/rules/active":
                snap = orch.rule_hub.get_active_snapshot()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "snapshot": snap.to_dict(),
                        "cache_stats": {
                            "frost_quarantine_gate": orch.frost_gate.cache_stats(),
                            "orchid_ips_calibrator": orch.ips_calibrator.cache_stats(),
                            "orchid_dispatch_log": orch.dispatch_log.cache_stats(),
                        },
                    },
                )
                return

            if parsed.path == "/api/dispatch/ledger":
                qs = parse_qs(parsed.query)
                query_id = qs.get("query_id", [None])[0]
                limit = int(qs.get("limit", ["100"])[0])
                entries = orch.dispatch_log.list_entries(query_id=query_id, limit=limit)
                summary = orch.dispatch_log.get_summary()
                chain = orch.dispatch_log.verify_chain()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "summary": summary.to_dict(),
                        "chain_verification": chain.to_dict(),
                        "entries": [e.to_dict() for e in entries],
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": parsed.path})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "INTERNAL_ERROR", "detail": str(exc)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        orch: OrchidRecallOrchestrator = self.server.orchestrator  # type: ignore[attr-defined]
        export_dir: Path = self.server.export_dir  # type: ignore[attr-defined]

        try:
            body = self._read_json_body()
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "INVALID_JSON", "detail": str(exc)})
            return

        try:
            if parsed.path == "/api/query/normalize":
                req = FlaskQueryRequest.from_dict(body)
                norm = orch.query_intake.normalize(req)
                self._send_json(HTTPStatus.OK, norm.to_dict())
                return

            if parsed.path == "/api/recall/search":
                req = FlaskQueryRequest.from_dict(body)
                norm = orch.query_intake.normalize(req)
                top_k = int(body.get("top_k", 12))
                mode = body.get("fusion_mode")
                res = orch.multi_recall.recall(norm, top_k=top_k, fusion_mode=mode)
                self._send_json(HTTPStatus.OK, res.to_dict())
                return

            if parsed.path == "/api/gate/arbitrate":
                raw_items = body.get("items") or ([body["item"]] if "item" in body else [body])
                items = [GateCheckInput.from_dict(item) for item in raw_items]
                if "rules_override" in body:
                    temp_gate = type(orch.frost_gate)(
                        rules=[QuarantineFrostRule.from_dict(r) for r in body["rules_override"]],
                        config_hash="adhoc-override",
                    )
                    decisions = temp_gate.arbitrate_batch(items)
                else:
                    decisions = orch.frost_gate.arbitrate_batch(items)
                self._send_json(HTTPStatus.OK, {"decisions": [d.to_dict() for d in decisions]})
                return

            if parsed.path == "/api/calibrate/score":
                items = [IpsCandidateInput.from_dict(item) for item in body.get("candidates", ())]
                temp = float(body["temperature"]) if body.get("temperature") is not None else None
                res = orch.ips_calibrator.calibrate_and_score(items, temperature_override=temp)
                self._send_json(HTTPStatus.OK, res.to_dict())
                return

            if parsed.path == "/api/quota/allocate":
                total = int(body.get("requested_total", 0))
                weights = {str(k): float(v) for k, v in (body.get("bench_weights") or {}).items()}
                caps = (
                    {str(k): int(v) for k, v in body["bench_caps"].items()}
                    if body.get("bench_caps") is not None
                    else None
                )
                if "candidates" in body:
                    cands = [LotPickCandidate.from_dict(c) for c in body["candidates"]]
                    plan = orch.quota_mixer.allocate_dispatch_pool(
                        requested_total=total,
                        bench_weights=weights,
                        candidates=cands,
                        bench_caps_override=caps,
                    )
                    self._send_json(HTTPStatus.OK, plan.to_dict())
                else:
                    alloc, items = orch.quota_mixer.allocate_integer_quotas(total, weights, caps)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "requested_total": total,
                            "allocated_total": sum(alloc.values()),
                            "allocations": alloc,
                            "items": [item.to_dict() for item in items],
                        },
                    )
                return

            if parsed.path == "/api/rules/publish":
                result = orch.publish_rules(
                    rules=list(body.get("rules", ())),
                    expected_version=int(body["expected_version"]),
                    operator=str(body.get("operator", "api-admin")),
                    note=str(body.get("note", "api publish")),
                )
                self._send_json(HTTPStatus.OK, result)
                return

            if parsed.path == "/api/rules/rollback":
                result = orch.rollback_rules(
                    target_version=int(body["target_version"]),
                    expected_version=int(body["expected_version"]),
                    operator=str(body.get("operator", "api-admin")),
                    note=str(body.get("note", "")),
                )
                self._send_json(HTTPStatus.OK, result)
                return

            if parsed.path == "/api/dispatch/export":
                filename = Path(str(body.get("filename", "dispatch_manifest.json"))).name
                target = export_dir / filename
                report = orch.dispatch_log.export_manifest_json(
                    output_path=target,
                    query_id=body.get("query_id"),
                )
                self._send_json(HTTPStatus.OK, report)
                return

            if parsed.path == "/api/eval/offline":
                k = int(body.get("k", 5))
                queries = [QueryEvalCase.from_dict(q) for q in body.get("queries", ())]
                ic = [InterceptionCase.from_dict(c) for c in body.get("interception_cases", ())]
                summary = orch.recall_eval.evaluate_batch(queries, interception_cases=ic, k=k)
                self._send_json(HTTPStatus.OK, summary.to_dict())
                return

            if parsed.path == "/api/pipeline/run":
                result = orch.run_pipeline(
                    raw_request=body,
                    top_k=int(body["top_k"]) if body.get("top_k") is not None else None,
                    fusion_mode=body.get("fusion_mode"),
                    record_ledger=bool(body.get("record_ledger", True)),
                )
                self._send_json(HTTPStatus.OK, result)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": parsed.path})
        except WalConcurrencyConflict as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": "STALE_VERSION_CONFLICT",
                    "expected_version": exc.expected_version,
                    "actual_version": exc.actual_version,
                    "detail": str(exc),
                },
            )
        except (KeyError, LookupError, ValueError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "BAD_REQUEST", "detail": str(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "INTERNAL_ERROR", "detail": str(exc)})


def run_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    db_path: str | Path | None = None,
    export_dir: str | Path | None = None,
    policy_path: str | Path | None = None,
    catalog_path: str | Path | None = None,
) -> None:
    """Start the multi-threaded standard library HTTP API server."""
    eff_db = db_path or os.environ.get("ORCHID_DB_PATH", "/tmp/orchid_flask_recall.sqlite3")
    eff_export = export_dir or os.environ.get("ORCHID_EXPORT_DIR", "/tmp/orchid_exports")
    eff_policy = policy_path or os.environ.get("ORCHID_POLICY_PATH")
    eff_catalog = catalog_path or os.environ.get("ORCHID_CATALOG_PATH")

    orch = OrchidRecallOrchestrator(
        db_path=eff_db,
        policy_path=eff_policy,
        catalog_path=eff_catalog,
    )
    server = OrchidApiServer((host, port), orchestrator=orch, export_dir=eff_export)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run orchid_flask_recall HTTP API server")
    parser.add_argument("--host", default=os.environ.get("ORCHID_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ORCHID_PORT", "8000")))
    parser.add_argument("--db-path", default=os.environ.get("ORCHID_DB_PATH", "/tmp/orchid_flask_recall.sqlite3"))
    parser.add_argument("--export-dir", default=os.environ.get("ORCHID_EXPORT_DIR", "/tmp/orchid_exports"))
    args = parser.parse_args(argv)
    run_server(host=args.host, port=args.port, db_path=args.db_path, export_dir=args.export_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
