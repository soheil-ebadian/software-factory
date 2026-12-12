"""Unit tests for deterministic SLA calculation engine (ER-2)."""

import unittest
from datetime import timedelta
from pathlib import Path
from typing import List

from sla_analyzer.ingestion import ingest_incident_directory
from sla_analyzer.models import (
    CreditTier,
    ExclusionCheck,
    ExclusionVerdict,
    NormalizedEvent,
    SLAContract,
    SourceType,
    TrustTier,
    parse_utc,
)
from sla_analyzer.sla_engine import (
    apply_exclusion_outcome,
    evaluate_sla,
    get_billing_month_minutes,
    load_sla_contract,
    select_credit_pct,
)

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data" / "inc_2026_1208"


def _make_buckets(
    start_iso: str, error_rates: List[float], unit_minutes: int = 5
) -> List[NormalizedEvent]:
    start = parse_utc(start_iso)
    events: List[NormalizedEvent] = []
    for i, rate in enumerate(error_rates, start=1):
        b_start = start + timedelta(minutes=(i - 1) * unit_minutes)
        b_end = b_start + timedelta(minutes=unit_minutes)
        events.append(
            NormalizedEvent(
                event_id=f"dd-{i:03d}",
                artifact_id="art-test",
                incident_id="INC-TEST",
                source_type=SourceType.DATADOG,
                trust_tier=TrustTier.TELEMETRY,
                timestamp_utc=b_start,
                author="datadog-metrics:test",
                content=f"error_rate={rate}",
                metrics_payload={
                    "event_kind": "metric_bucket",
                    "bucket_start_utc": b_start.isoformat(),
                    "bucket_end_utc": b_end.isoformat(),
                    "duration_minutes": unit_minutes,
                    "error_rate": rate,
                },
            )
        )
    return events


class TestSLAEngine(unittest.TestCase):
    def test_evaluate_synthetic_incident_exact_math(self) -> None:
        ingested = ingest_incident_directory(SAMPLE_DIR)
        contract = load_sla_contract(SAMPLE_DIR / "sla_contract.json")

        ev = evaluate_sla(ingested.incident_meta["incident_id"], ingested.events, contract)

        # Dec 2026 has 31 days = 44,640 minutes
        self.assertEqual(ev.billing_month_minutes, 44640)
        # 9 buckets >= 5% (45m) + 2 degraded buckets 2.2%-2.8% (10m) = 55m total customer impact
        self.assertEqual(ev.qualifying_downtime_minutes, 45)
        self.assertEqual(ev.degraded_non_qualifying_minutes, 10)
        self.assertEqual(ev.total_impact_minutes, 55)
        self.assertEqual(len(ev.qualifying_intervals), 9)
        # (1 - 45 / 44640) * 100 = 99.8991935... -> 99.8992
        self.assertEqual(ev.achieved_uptime_pct, 99.8992)
        self.assertTrue(ev.sla_breached)
        self.assertEqual(ev.credit_pct_eligible, 10.0)
        # Last impacted bucket ends 2026-12-08T14:55:00Z + 30 days = 2027-01-07T14:55:00Z
        self.assertEqual(ev.claim_deadline_utc, parse_utc("2027-01-07T14:55:00Z"))
        self.assertFalse(ev.exclusions_blocking)

    def test_billing_month_minutes_handles_30_31_and_leap_feb(self) -> None:
        self.assertEqual(get_billing_month_minutes(parse_utc("2026-11-10T00:00:00Z")), 43200)
        self.assertEqual(get_billing_month_minutes(parse_utc("2026-12-08T00:00:00Z")), 44640)
        self.assertEqual(get_billing_month_minutes(parse_utc("2026-02-15T00:00:00Z")), 40320)
        self.assertEqual(get_billing_month_minutes(parse_utc("2028-02-15T00:00:00Z")), 41760)

    def test_credit_tier_selection_independent_of_order(self) -> None:
        # Deliberately unsorted tiers
        tiers = [
            CreditTier(max_uptime_pct=99.95, credit_pct=10.0),
            CreditTier(max_uptime_pct=95.0, credit_pct=100.0),
            CreditTier(max_uptime_pct=99.0, credit_pct=25.0),
        ]
        self.assertEqual(select_credit_pct(99.95, tiers), 0.0)   # exact boundary = no breach
        self.assertEqual(select_credit_pct(99.9499, tiers), 10.0)
        self.assertEqual(select_credit_pct(98.5, tiers), 25.0)
        self.assertEqual(select_credit_pct(94.2, tiers), 100.0)

    def test_non_breach_short_outage(self) -> None:
        contract = load_sla_contract(SAMPLE_DIR / "sla_contract.json")
        # 2 qualifying buckets (10 min) in Dec (44,640m) -> 99.9776% >= 99.95%
        events = _make_buckets("2026-12-08T14:00:00Z", [0.001, 0.25, 0.12, 0.002])
        ev = evaluate_sla("INC-SHORT", events, contract)

        self.assertEqual(ev.qualifying_downtime_minutes, 10)
        self.assertFalse(ev.sla_breached)
        self.assertEqual(ev.credit_pct_eligible, 0.0)

    def test_exclusion_applies_blocks_credit(self) -> None:
        ingested = ingest_incident_directory(SAMPLE_DIR)
        contract = load_sla_contract(SAMPLE_DIR / "sla_contract.json")
        ev = evaluate_sla(ingested.incident_meta["incident_id"], ingested.events, contract)

        blocked = apply_exclusion_outcome(
            ev,
            [
                ExclusionCheck(
                    exclusion_clause="customer_misconfiguration",
                    verdict=ExclusionVerdict.APPLIES,
                    rationale="Customer pushed broken schema migration.",
                    cited_event_ids=["slack-002"],
                )
            ],
        )
        self.assertTrue(blocked.sla_breached)
        self.assertTrue(blocked.exclusions_blocking)
        self.assertEqual(blocked.credit_pct_eligible, 0.0)


if __name__ == "__main__":
    unittest.main()
