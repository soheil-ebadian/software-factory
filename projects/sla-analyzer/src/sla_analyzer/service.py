"""Framework-agnostic SLA Analyzer Service layer (Step 3).

Keeps all HTTP/API business logic decoupled from the transport layer so the same
service runs inside our zero-dependency stdlib HTTP server, FastAPI/Uvicorn,
FastMCP tools (Step 5), or unit tests without duplicating a single line.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from sla_analyzer.db_cli import analyze_incident_from_db
from sla_analyzer.llm_client import create_llm_client
from sla_analyzer.models import Audience
from sla_analyzer.storage import HiveSQLiteRepository


class SLAService:
    """Core service controller orchestrating Hive DB queries, analysis & triggers."""

    def __init__(self, lakehouse_dir: Path, sample_root: Optional[Path] = None) -> None:
        self.repo = HiveSQLiteRepository(lakehouse_dir)
        self.sample_root = sample_root
        self.trigger_log: List[Dict[str, Any]] = []

    def health(self) -> Dict[str, Any]:
        incidents = self.repo.list_incidents()
        return {
            "status": "ok",
            "service": "sla-analyzer",
            "warehouse": str(self.repo.db_path),
            "incidents_loaded": len(incidents),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }

    def seed_sample_incidents(self) -> Dict[str, Any]:
        if not self.sample_root or not self.sample_root.exists():
            raise FileNotFoundError(f"Sample root directory not found: {self.sample_root}")
        manifests = sorted(self.sample_root.glob("*/incident_manifest.json"))
        loaded = [self.repo.ingest_and_store_incident(m.parent) for m in manifests]
        return {"loaded_count": len(loaded), "incidents": loaded}

    def list_incidents(
        self,
        year: Optional[int] = None,
        month: Optional[int] = None,
        vendor: Optional[str] = None,
    ) -> Dict[str, Any]:
        rows = self.repo.list_incidents(year=year, month=month, vendor=vendor)
        return {"count": len(rows), "incidents": rows}

    def get_incident_events(
        self,
        incident_id: str,
        source: Optional[str] = None,
        trust_tier: Optional[int] = None,
    ) -> Dict[str, Any]:
        events = self.repo.query_events(incident_id, source=source, trust_tier=trust_tier)
        if not events:
            # Verify whether incident exists at all vs empty filter
            all_inc_ids = {r["incident_id"] for r in self.repo.list_incidents()}
            if incident_id not in all_inc_ids:
                raise KeyError(f"Incident '{incident_id}' not found")
        return {
            "incident_id": incident_id,
            "count": len(events),
            "events": [
                {
                    "event_id": e.event_id,
                    "source_type": e.source_type.value,
                    "trust_tier": e.trust_tier.value,
                    "trust_tier_name": e.trust_tier.name,
                    "timestamp_utc": e.timestamp_utc.isoformat(),
                    "author": e.author,
                    "content": e.content,
                    "metrics_payload": e.metrics_payload,
                    "permalink": e.permalink,
                }
                for e in events
            ],
        }

    def analyze_incident(
        self,
        incident_id: str,
        provider: str = "mock",
        model: Optional[str] = None,
    ) -> Dict[str, Any]:
        client = create_llm_client(provider=provider, model=model)
        viewpoint, _ = analyze_incident_from_db(
            self.repo,
            incident_id=incident_id,
            llm_client=client,
        )
        ev = viewpoint.sla_evaluation
        return {
            "incident_id": viewpoint.incident_id,
            "title": viewpoint.title,
            "vendor_name": viewpoint.vendor_name,
            "service_name": viewpoint.service_name,
            "region": viewpoint.region,
            "provider": provider,
            "sla_evaluation": {
                "billing_month_minutes": ev.billing_month_minutes,
                "qualifying_downtime_minutes": ev.qualifying_downtime_minutes,
                "degraded_non_qualifying_minutes": ev.degraded_non_qualifying_minutes,
                "total_impact_minutes": ev.total_impact_minutes,
                "achieved_uptime_pct": ev.achieved_uptime_pct,
                "sla_breached": ev.sla_breached,
                "exclusions_blocking": ev.exclusions_blocking,
                "credit_pct_eligible": ev.credit_pct_eligible,
                "claim_deadline_utc": ev.claim_deadline_utc.isoformat(),
            },
            "requires_human_review": viewpoint.requires_human_review,
            "review_reasons": viewpoint.review_reasons,
            "exclusion_checks": [
                {
                    "exclusion_clause": c.exclusion_clause,
                    "verdict": c.verdict.value,
                    "confidence": c.confidence,
                    "cited_event_ids": c.cited_event_ids,
                }
                for c in viewpoint.exclusion_checks
            ],
        }

    def get_report(self, incident_id: str, audience_str: str) -> Dict[str, Any]:
        try:
            audience = Audience(audience_str)
        except ValueError as exc:
            raise ValueError(
                f"Invalid audience '{audience_str}'. Must be one of: engineering, executive, vendor_claim."
            ) from exc

        md = self.repo.get_viewpoint_report(incident_id, audience)
        if md is None:
            raise KeyError(
                f"Report '{audience.value}' not found for '{incident_id}'. Run POST /api/incidents/{incident_id}/analyze first."
            )
        return {
            "incident_id": incident_id,
            "audience": audience.value,
            "markdown": md,
        }

    def handle_webhook_trigger(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Handle an inbound event trigger (e.g., PagerDuty incident.resolved or Slack command)."""
        source = str(payload.get("source", "pagerduty_webhook"))
        event_type = str(payload.get("event_type", "incident.resolved"))
        incident_id = payload.get("incident_id")
        if not incident_id:
            raise ValueError("Webhook payload must include 'incident_id'")

        provider = str(payload.get("provider", "mock"))
        model = payload.get("model")

        analysis = self.analyze_incident(incident_id=str(incident_id), provider=provider, model=model)
        record = {
            "triggered_at_utc": datetime.now(timezone.utc).isoformat(),
            "source": source,
            "event_type": event_type,
            "incident_id": incident_id,
            "provider": provider,
            "sla_breached": analysis["sla_evaluation"]["sla_breached"],
            "exclusions_blocking": analysis["sla_evaluation"]["exclusions_blocking"],
            "credit_pct_eligible": analysis["sla_evaluation"]["credit_pct_eligible"],
        }
        self.trigger_log.insert(0, record)
        self.trigger_log = self.trigger_log[:25]
        return {"trigger": record, "analysis": analysis}

    def list_triggers(self) -> Dict[str, Any]:
        return {"count": len(self.trigger_log), "triggers": self.trigger_log}

    def monthly_rollup(self, year: int, month: int) -> Dict[str, Any]:
        rows = self.repo.monthly_sla_summary(year=year, month=month)
        return {"year": year, "month": month, "rows": rows}
