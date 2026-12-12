"""Deterministic SLA contract loader & calculation engine (ER-2).

All downtime bucketing, monthly uptime arithmetic, credit tier matching,
and claim deadline calculations execute deterministically in Python—never
inside an LLM—guaranteeing 100% math accuracy and auditability.
"""

from __future__ import annotations

import calendar
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional

from sla_analyzer.models import (
    CreditTier,
    ExclusionCheck,
    ExclusionVerdict,
    NormalizedEvent,
    QualifyingInterval,
    SLAContract,
    SLAEvaluation,
    SourceType,
    TrustTier,
    parse_utc,
)


def load_sla_contract(path: Path) -> SLAContract:
    """Load and validate a structured vendor SLA contract JSON file."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    tiers = [
        CreditTier(
            max_uptime_pct=float(t["max_uptime_pct"]),
            credit_pct=float(t["credit_pct"]),
        )
        for t in raw["credit_tiers"]
    ]
    return SLAContract(
        sla_contract_id=raw["sla_contract_id"],
        vendor_name=raw["vendor_name"],
        service_name=raw["service_name"],
        monthly_uptime_target=float(raw["monthly_uptime_target"]),
        downtime_unit_minutes=int(raw["downtime_unit_minutes"]),
        error_rate_threshold=float(raw["error_rate_threshold"]),
        claim_window_days=int(raw["claim_window_days"]),
        exclusions=list(raw.get("exclusions", [])),
        credit_tiers=tiers,
    )


def get_billing_month_minutes(reference_utc: datetime) -> int:
    """Return exact number of minutes in reference_utc's calendar month."""
    days_in_month = calendar.monthrange(reference_utc.year, reference_utc.month)[1]
    return days_in_month * 24 * 60


def select_credit_pct(achieved_uptime_pct: float, credit_tiers: List[CreditTier]) -> float:
    """Select the highest eligible credit percentage for achieved_uptime_pct.

    A tier applies when achieved_uptime_pct is strictly below tier.max_uptime_pct.
    Immune to tier ordering in input JSON.
    """
    matching = [t for t in credit_tiers if achieved_uptime_pct < t.max_uptime_pct]
    if not matching:
        return 0.0
    return max(matching, key=lambda t: t.credit_pct).credit_pct


def evaluate_sla(
    incident_id: str,
    events: List[NormalizedEvent],
    contract: SLAContract,
    degraded_threshold: float = 0.01,
    exclusions_blocking: bool = False,
) -> SLAEvaluation:
    """Evaluate Tier 1 Datadog metric buckets strictly against SLAContract rules."""
    metric_buckets = [
        e
        for e in events
        if e.source_type == SourceType.DATADOG
        and e.trust_tier == TrustTier.TELEMETRY
        and e.metrics_payload.get("event_kind") == "metric_bucket"
    ]
    if not metric_buckets:
        raise ValueError(
            "Cannot evaluate SLA: no Tier 1 Datadog metric_bucket events found."
        )

    qualifying_intervals: List[QualifyingInterval] = []
    qualifying_minutes = 0
    degraded_minutes = 0
    last_impacted_end_utc: Optional[datetime] = None

    for bucket in metric_buckets:
        payload = bucket.metrics_payload
        duration_min = int(payload["duration_minutes"])
        if duration_min != contract.downtime_unit_minutes:
            raise ValueError(
                f"Bucket {bucket.event_id} has duration {duration_min}m, expected "
                f"contract downtime_unit_minutes={contract.downtime_unit_minutes}m."
            )

        error_rate = float(payload["error_rate"])
        start_utc = parse_utc(payload["bucket_start_utc"])
        end_utc = parse_utc(payload["bucket_end_utc"])

        if error_rate >= contract.error_rate_threshold:
            qualifying_minutes += duration_min
            qualifying_intervals.append(
                QualifyingInterval(
                    start_utc=start_utc,
                    end_utc=end_utc,
                    avg_error_rate=error_rate,
                    cited_event_ids=[bucket.event_id],
                )
            )
            last_impacted_end_utc = end_utc
        elif error_rate >= degraded_threshold:
            degraded_minutes += duration_min
            last_impacted_end_utc = end_utc

    anchor_dt = metric_buckets[0].timestamp_utc
    month_minutes = get_billing_month_minutes(anchor_dt)

    # Exact unrounded uptime for threshold comparisons (ER-2)
    achieved_uptime_exact = (1.0 - (qualifying_minutes / month_minutes)) * 100.0
    achieved_uptime_display = round(achieved_uptime_exact, 4)

    sla_breached = achieved_uptime_exact < contract.monthly_uptime_target
    raw_credit_pct = select_credit_pct(achieved_uptime_exact, contract.credit_tiers)
    credit_pct_eligible = 0.0 if exclusions_blocking else raw_credit_pct

    incident_end_utc = last_impacted_end_utc or parse_utc(
        metric_buckets[-1].metrics_payload["bucket_end_utc"]
    )
    claim_deadline_utc = incident_end_utc + timedelta(days=contract.claim_window_days)

    return SLAEvaluation(
        incident_id=incident_id,
        sla_contract_id=contract.sla_contract_id,
        billing_month_minutes=month_minutes,
        total_impact_minutes=qualifying_minutes + degraded_minutes,
        qualifying_downtime_minutes=qualifying_minutes,
        degraded_non_qualifying_minutes=degraded_minutes,
        achieved_uptime_pct=achieved_uptime_display,
        sla_breached=sla_breached,
        credit_pct_eligible=credit_pct_eligible,
        claim_deadline_utc=claim_deadline_utc,
        qualifying_intervals=qualifying_intervals,
        exclusions_blocking=exclusions_blocking,
    )


def apply_exclusion_outcome(
    evaluation: SLAEvaluation,
    exclusion_checks: List[ExclusionCheck],
) -> SLAEvaluation:
    """Apply LLM-verified SLA exclusion verdicts to a deterministic SLAEvaluation.

    If any contractual exclusion verdict is APPLIES, credit eligibility is blocked (0%).
    """
    blocking = any(check.verdict == ExclusionVerdict.APPLIES for check in exclusion_checks)
    if not blocking:
        return evaluation
    return replace(
        evaluation,
        exclusions_blocking=True,
        credit_pct_eligible=0.0,
    )
