"""Multi-audience viewpoint renderer (ER-5).

Projects ONE verified canonical `IncidentViewpoint` into three distinct Markdown
documents (Engineering Postmortem, Executive Brief, Vendor SLA Credit Claim),
guaranteeing 100% numeric consistency and full citation traceability across views.
"""

from __future__ import annotations

from datetime import datetime
from typing import Dict, Iterable, List, Optional, Set

from sla_analyzer.models import (
    Audience,
    IncidentViewpoint,
    MilestonePhase,
    NormalizedEvent,
    RawArtifact,
    TimelineMilestone,
)


def _fmt_utc(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")


def _fmt_citations(event_ids: Iterable[str]) -> str:
    unique_ordered = list(dict.fromkeys(event_ids))
    return " ".join(f"`[{eid}]`" for eid in unique_ordered)


def _milestone_by_phase(
    milestones: List[TimelineMilestone], phase: MilestonePhase
) -> Optional[TimelineMilestone]:
    for ms in milestones:
        if ms.phase == phase:
            return ms
    return None


def _minutes_between(
    start: Optional[TimelineMilestone], end: Optional[TimelineMilestone]
) -> Optional[float]:
    if not start or not end:
        return None
    return round((end.timestamp_utc - start.timestamp_utc).total_seconds() / 60.0, 1)


def _collect_cited_event_ids(
    viewpoint: IncidentViewpoint, event_index: Dict[str, NormalizedEvent]
) -> List[str]:
    cited: Set[str] = set(viewpoint.root_cause_citations)
    for ms in viewpoint.milestones:
        cited.update(ms.cited_event_ids)
    for ex in viewpoint.exclusion_checks:
        cited.update(ex.cited_event_ids)
    for disc in viewpoint.discrepancies:
        cited.update(disc.cited_event_ids)
    for interval in viewpoint.sla_evaluation.qualifying_intervals:
        cited.update(interval.cited_event_ids)

    return sorted(
        (eid for eid in cited if eid in event_index),
        key=lambda eid: (event_index[eid].timestamp_utc, eid),
    )


def _render_review_banner(viewpoint: IncidentViewpoint) -> str:
    if not viewpoint.requires_human_review or not viewpoint.review_reasons:
        return ""
    lines = ["## Audit & Human Review Notices", ""]
    for reason in viewpoint.review_reasons:
        lines.append(f"- {reason}")
    lines.append("")
    return "\n".join(lines)


def _render_evidence_appendix(
    cited_ids: List[str],
    event_index: Dict[str, NormalizedEvent],
    artifacts: List[RawArtifact],
    include_hashes: bool = True,
) -> str:
    lines = [
        "## Evidence Appendix (Citation Index)",
        "",
        "| Event ID | Source | Trust Tier | UTC Timestamp | Author | Excerpt |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for eid in cited_ids:
        ev = event_index[eid]
        excerpt = ev.content.replace("|", "\\|").replace("\n", " ")
        if len(excerpt) > 130:
            excerpt = excerpt[:127] + "..."
        lines.append(
            f"| `[{eid}]` | {ev.source_type.value} | Tier {ev.trust_tier.value} ({ev.trust_tier.name}) "
            f"| {_fmt_utc(ev.timestamp_utc)} | {ev.author} | {excerpt} |"
        )

    if include_hashes and artifacts:
        lines.extend(
            [
                "",
                "### Raw Artifact Provenance (SHA-256)",
                "",
                "| Source | Artifact ID | SHA-256 Digest |",
                "| :--- | :--- | :--- |",
            ]
        )
        for art in artifacts:
            lines.append(
                f"| {art.source_type.value} | `{art.artifact_id}` | `{art.sha256_hash[:16]}...` |"
            )

    lines.append("")
    return "\n".join(lines)


def render_engineering_postmortem(
    viewpoint: IncidentViewpoint,
    event_index: Dict[str, NormalizedEvent],
    artifacts: List[RawArtifact],
) -> str:
    """Render Audience 1: Detailed Engineering / SRE Postmortem."""
    ev = viewpoint.sla_evaluation
    ms_first = _milestone_by_phase(viewpoint.milestones, MilestonePhase.FIRST_SYMPTOM)
    ms_det = _milestone_by_phase(viewpoint.milestones, MilestonePhase.DETECTED)
    ms_ack = _milestone_by_phase(viewpoint.milestones, MilestonePhase.VENDOR_ACK)
    ms_res = _milestone_by_phase(viewpoint.milestones, MilestonePhase.RESOLVED)

    mttd = _minutes_between(ms_first, ms_det)
    mttr = _minutes_between(ms_first, ms_res)
    vendor_lag = _minutes_between(ms_first, ms_ack)

    lines = [
        f"# Engineering Postmortem: {viewpoint.title}",
        "",
        f"- **Incident ID:** `{viewpoint.incident_id}`",
        f"- **Vendor / Service:** {viewpoint.vendor_name} — {viewpoint.service_name} (`{viewpoint.region}`)",
        f"- **Total Customer-Facing Impact:** `{ev.total_impact_minutes}` minutes "
        f"(`{ev.qualifying_downtime_minutes}` min severe/SLA-qualifying + "
        f"`{ev.degraded_non_qualifying_minutes}` min degraded)",
        f"- **MTTD (First Symptom -> PagerDuty Trigger):** `{mttd}` min" if mttd is not None else "- **MTTD:** N/A",
        f"- **MTTR (First Symptom -> Resolved):** `{mttr}` min" if mttr is not None else "- **MTTR:** N/A",
        f"- **Vendor Acknowledgement Lag:** `{vendor_lag}` min" if vendor_lag is not None else "- **Vendor Ack Lag:** N/A",
        f"- **SLA Status:** {'BREACHED' if ev.sla_breached else 'MET'} "
        f"(`{ev.achieved_uptime_pct:.4f}%` achieved; `{ev.credit_pct_eligible:.1f}%` credit eligible)",
        "",
    ]

    banner = _render_review_banner(viewpoint)
    if banner:
        lines.append(banner)

    lines.extend(
        [
            "## Root Cause",
            "",
            f"{viewpoint.root_cause_summary} {_fmt_citations(viewpoint.root_cause_citations)}",
            "",
            "## Ruled-Out Hypotheses (Red Herrings)",
            "",
        ]
    )
    for hyp in viewpoint.ruled_out_hypotheses:
        lines.append(f"- {hyp}")

    lines.extend(
        [
            "",
            "## Reconstructed UTC Timeline",
            "",
            "| Phase | Timestamp (UTC) | Summary | Confidence | Citations |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    for ms in viewpoint.milestones:
        lines.append(
            f"| `{ms.phase.value}` | {_fmt_utc(ms.timestamp_utc)} | {ms.summary} "
            f"| {ms.confidence:.2f} | {_fmt_citations(ms.cited_event_ids)} |"
        )

    if viewpoint.discrepancies:
        lines.extend(
            [
                "",
                "## Cross-Source Discrepancies & Conflict Resolution",
                "",
                "| Topic | Conflict Observed | Resolution Basis | Citations |",
                "| :--- | :--- | :--- | :--- |",
            ]
        )
        for disc in viewpoint.discrepancies:
            lines.append(
                f"| `{disc.topic}` | {disc.description} | {disc.resolution_basis} "
                f"| {_fmt_citations(disc.cited_event_ids)} |"
            )

    lines.extend(["", "## Engineering Action Items", ""])
    for item in viewpoint.action_items:
        lines.append(f"- [ ] {item}")

    lines.append("")
    cited_ids = _collect_cited_event_ids(viewpoint, event_index)
    lines.append(_render_evidence_appendix(cited_ids, event_index, artifacts))
    return "\n".join(lines)


def render_executive_brief(
    viewpoint: IncidentViewpoint,
    event_index: Dict[str, NormalizedEvent],
    artifacts: List[RawArtifact],
) -> str:
    """Render Audience 2: Concise Executive / Leadership Impact Brief."""
    ev = viewpoint.sla_evaluation
    ms_first = _milestone_by_phase(viewpoint.milestones, MilestonePhase.FIRST_SYMPTOM)
    ms_ack = _milestone_by_phase(viewpoint.milestones, MilestonePhase.VENDOR_ACK)
    vendor_lag = _minutes_between(ms_first, ms_ack)

    verdict_text = (
        f"**SLA BREACHED — Eligible for {ev.credit_pct_eligible:.1f}% Service Credit**"
        if ev.sla_breached and not ev.exclusions_blocking and ev.credit_pct_eligible > 0
        else (
            "**SLA BREACHED — Credit Blocked by Contractual Exclusion**"
            if ev.sla_breached and ev.exclusions_blocking
            else "**Within Contractual SLA Target**"
        )
    )

    lines = [
        f"# Executive Incident & Vendor SLA Brief: {viewpoint.incident_id}",
        "",
        f"**Incident:** {viewpoint.title}",
        f"**Verdict:** {verdict_text}",
        "",
        "## Impact & SLA Scorecard",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| Cloud Vendor / Service | {viewpoint.vendor_name} — {viewpoint.service_name} (`{viewpoint.region}`) |",
        f"| Total Customer-Facing Impact | **{ev.total_impact_minutes} minutes** (`{ev.qualifying_downtime_minutes}` min severe + `{ev.degraded_non_qualifying_minutes}` min degraded) |",
        f"| Contractual SLA Qualifying Downtime | **{ev.qualifying_downtime_minutes} minutes** (out of `{ev.billing_month_minutes:,}` billing-month minutes) |",
        f"| Achieved Monthly Uptime | **{ev.achieved_uptime_pct:.4f}%** |",
        f"| Eligible Service Credit | **{ev.credit_pct_eligible:.1f}%** (must file by `{_fmt_utc(ev.claim_deadline_utc)}`) |",
        f"| Vendor Status Page Ack Lag | **{vendor_lag} minutes** after internal Datadog detection |"
        if vendor_lag is not None
        else "| Vendor Status Page Ack Lag | N/A |",
        "",
        "## Business Impact",
        "",
        viewpoint.business_impact_summary,
        "",
        "## Root Cause & Vendor Accountability",
        "",
        f"{viewpoint.root_cause_summary} {_fmt_citations(viewpoint.root_cause_citations)}",
        "",
        (
            "**SLA Exclusion Impact:** One or more contractual exclusions apply to this incident, "
            "so vendor service credit is **blocked (`0.0%`)** and no external claim should be filed."
            if ev.exclusions_blocking
            else (
                "Engineering verified and ruled out all contractual SLA exclusions, clearing the path for vendor credit recovery."
                if ev.sla_breached
                else "All contractual exclusions were ruled out, and qualifying downtime remained within the vendor's monthly SLA target."
            )
        ),
        "",
    ]

    banner = _render_review_banner(viewpoint)
    if banner:
        lines.append(banner)

    lines.extend(["## Recommended Next Steps", ""])
    for idx, item in enumerate(viewpoint.action_items, start=1):
        lines.append(f"{idx}. {item}")

    lines.append("")
    cited_ids = _collect_cited_event_ids(viewpoint, event_index)
    lines.append(_render_evidence_appendix(cited_ids, event_index, artifacts, include_hashes=False))
    return "\n".join(lines)


def render_vendor_sla_claim(
    viewpoint: IncidentViewpoint,
    event_index: Dict[str, NormalizedEvent],
    artifacts: List[RawArtifact],
) -> str:
    """Render Audience 3: Formal Cloud Vendor SLA Service Credit Claim Package."""
    ev = viewpoint.sla_evaluation

    lines = [
        f"# Formal SLA Service Credit Claim — {viewpoint.vendor_name}",
        "",
        f"- **Customer Incident Reference:** `{viewpoint.incident_id}`",
        f"- **Governing SLA Contract:** `{ev.sla_contract_id}`",
        f"- **Affected Service & Region:** {viewpoint.service_name} (`{viewpoint.region}`)",
        f"- **Requested Service Credit:** **{ev.credit_pct_eligible:.1f}%** of monthly service fee",
        f"- **Contractual Filing Deadline:** `{_fmt_utc(ev.claim_deadline_utc)}`",
        f"- **Exclusions Blocking Credit:** `{'YES' if ev.exclusions_blocking else 'NO'}`",
        "",
        "## 1. Executive Claim Summary",
        "",
        f"{viewpoint.root_cause_summary} {_fmt_citations(viewpoint.root_cause_citations)}",
        "",
        "## 2. Deterministic Monthly Uptime & Credit Calculation",
        "",
        f"- **Billing Month Total Minutes:** `{ev.billing_month_minutes:,}` minutes",
        f"- **Qualifying Unavailability Intervals:** `{len(ev.qualifying_intervals)}` consecutive intervals totaling **`{ev.qualifying_downtime_minutes}` minutes** meeting the contractual error-rate threshold.",
        f"- **Excluded Degraded Intervals (Good-Faith Exclusion):** `{ev.degraded_non_qualifying_minutes}` minutes with error rates below the contractual threshold are excluded from this credit calculation.",
        f"- **Monthly Uptime Formula:** `(1 - {ev.qualifying_downtime_minutes} / {ev.billing_month_minutes}) * 100 = {ev.achieved_uptime_pct:.4f}%`",
        (
            f"- **Contractual Outcome:** **DO NOT FILE CLAIM** — Although raw telemetry recorded `{ev.achieved_uptime_pct:.4f}%` uptime, a contractual SLA exclusion applies (`exclusions_blocking=True`), reducing eligible service credit to **`0.0%`**."
            if ev.exclusions_blocking
            else (
                f"- **Contractual Outcome:** Achieved uptime of **`{ev.achieved_uptime_pct:.4f}%`** falls below the target threshold, qualifying for a **`{ev.credit_pct_eligible:.1f}%`** service credit."
                if ev.sla_breached
                else f"- **Contractual Outcome:** **NO CLAIM ELIGIBLE** — Achieved uptime of **`{ev.achieved_uptime_pct:.4f}%`** remains within the contractual monthly SLA target (`0.0%` credit)."
            )
        ),
        "",
        "## 3. Hard Telemetry Proof: Qualifying Downtime Intervals (Datadog Tier 1)",
        "",
        "| # | Window Start (UTC) | Window End (UTC) | Avg Error Rate | Telemetry Citation |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for idx, interval in enumerate(ev.qualifying_intervals, start=1):
        lines.append(
            f"| {idx} | {_fmt_utc(interval.start_utc)} | {_fmt_utc(interval.end_utc)} "
            f"| **{interval.avg_error_rate * 100:.2f}%** | {_fmt_citations(interval.cited_event_ids)} |"
        )

    lines.extend(
        [
            "",
            "## 4. Contractual SLA Exclusion Verification & Rebuttals",
            "",
            "| Exclusion Clause | Verdict | Evidence-Backed Rebuttal | Citations |",
            "| :--- | :--- | :--- | :--- |",
        ]
    )
    for ex in viewpoint.exclusion_checks:
        lines.append(
            f"| `{ex.exclusion_clause}` | `{ex.verdict.value}` | {ex.rationale} "
            f"| {_fmt_citations(ex.cited_event_ids)} |"
        )

    lines.append("")
    banner = _render_review_banner(viewpoint)
    if banner:
        lines.append(banner)

    cited_ids = _collect_cited_event_ids(viewpoint, event_index)
    lines.append(_render_evidence_appendix(cited_ids, event_index, artifacts, include_hashes=True))
    return "\n".join(lines)


def render_all_viewpoints(
    viewpoint: IncidentViewpoint,
    event_index: Dict[str, NormalizedEvent],
    artifacts: List[RawArtifact],
) -> Dict[Audience, str]:
    """Render all three audience viewpoints from one canonical IncidentViewpoint."""
    return {
        Audience.ENGINEERING: render_engineering_postmortem(viewpoint, event_index, artifacts),
        Audience.EXECUTIVE: render_executive_brief(viewpoint, event_index, artifacts),
        Audience.VENDOR_CLAIM: render_vendor_sla_claim(viewpoint, event_index, artifacts),
    }
