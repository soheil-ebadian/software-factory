"""Unit tests for core domain models and validation invariants."""

import unittest
from datetime import datetime, timezone

from sla_analyzer.models import (
    CreditTier,
    MilestonePhase,
    NormalizedEvent,
    SLAContract,
    SourceType,
    TimelineMilestone,
    TrustTier,
    parse_utc,
)


class TestModels(unittest.TestCase):
    def test_parse_utc_supports_z_and_offset(self) -> None:
        dt_z = parse_utc("2026-12-08T14:03:00Z")
        dt_est = parse_utc("2026-12-08T09:03:00-05:00")
        self.assertEqual(dt_z, dt_est)
        self.assertEqual(dt_z.tzinfo, timezone.utc)

    def test_naive_datetime_rejected(self) -> None:
        with self.assertRaises(ValueError):
            NormalizedEvent(
                event_id="dd-001",
                artifact_id="art-dd",
                incident_id="INC-2026-1208",
                source_type=SourceType.DATADOG,
                trust_tier=TrustTier.TELEMETRY,
                timestamp_utc=datetime(2026, 12, 8, 14, 3, 0),  # naive!
                author="datadog-monitor",
                content="Error rate spiked to 42%",
            )

    def test_milestone_requires_citations(self) -> None:
        with self.assertRaises(ValueError):
            TimelineMilestone(
                milestone_id="ms-1",
                phase=MilestonePhase.OUTAGE_START,
                timestamp_utc=parse_utc("2026-12-08T14:03:00Z"),
                summary="DB error rate crossed threshold",
                cited_event_ids=[],  # forbidden!
            )

    def test_sla_contract_validation(self) -> None:
        contract = SLAContract(
            sla_contract_id="sla-cloudvendorx-pg-v1",
            vendor_name="CloudVendorX",
            service_name="Managed Postgres (Multi-AZ)",
            monthly_uptime_target=99.95,
            downtime_unit_minutes=5,
            error_rate_threshold=0.05,
            claim_window_days=30,
            exclusions=["customer_misconfiguration", "scheduled_maintenance"],
            credit_tiers=[
                CreditTier(max_uptime_pct=99.95, credit_pct=10.0),
                CreditTier(max_uptime_pct=99.00, credit_pct=25.0),
            ],
        )
        self.assertEqual(contract.monthly_uptime_target, 99.95)
        self.assertEqual(len(contract.credit_tiers), 2)


if __name__ == "__main__":
    unittest.main()
