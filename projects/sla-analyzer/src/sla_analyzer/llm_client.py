"""LLM client protocol, prompt builder, and deterministic offline MockLLMClient (ER-3).

Isolating LLM calls behind the narrow `LLMClient` protocol allows offline unit
tests and CI evals to run deterministically with zero API keys, while live
providers (Gemini / OpenAI) plug in cleanly in Step 6.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Protocol, Tuple

from sla_analyzer.models import NormalizedEvent, SLAContract, SLAEvaluation

EVENT_LINE_RE = re.compile(
    r"^\[(?P<event_id>[a-z]+-\d+)\s*\|\s*Tier\s*(?P<tier>\d+)\s*[^|]*\|\s*(?P<source>[a-z]+)\s*\|\s*(?P<ts>[^|]+)\|\s*(?P<author>[^\]]+)\]\s*(?P<content>.+)$"
)


class LLMClient(Protocol):
    """Minimal provider-agnostic interface for structured incident extraction."""

    def extract_incident_json(self, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
        """Return structured JSON matching the ER-3 extraction schema."""
        ...


def format_event_log_for_prompt(events: List[NormalizedEvent]) -> str:
    """Format UTC-sorted events with explicit citation tags for grounded extraction."""
    lines: List[str] = []
    for event in events:
        ts_str = event.timestamp_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.append(
            f"[{event.event_id} | Tier {event.trust_tier.value} {event.trust_tier.name} "
            f"| {event.source_type.value} | {ts_str} | {event.author}] {event.content}"
        )
    return "\n".join(lines)


def build_extraction_prompts(
    incident_meta: Dict[str, Any],
    events: List[NormalizedEvent],
    contract: SLAContract,
    sla_evaluation: SLAEvaluation,
) -> Tuple[str, str]:
    """Construct strict system and user prompts enforcing grounding and trust tiers."""
    system_prompt = (
        "You are a Principal SRE & Cloud Vendor SLA Analyst. Analyze the chronological "
        "multi-source incident event log and return ONLY valid JSON matching the exact schema below.\n\n"
        "STRICT RULES:\n"
        "1. TRUST HIERARCHY: Tier 1 (Datadog/PagerDuty telemetry) overrides Tier 2 (Docs) and "
        "Tier 3 (Slack/Zoom chatter) for outage start/end timestamps and error magnitude.\n"
        "2. CHRONOLOGICAL RED-HERRING CHECK: Early war-room hypotheses (e.g., suspecting a deploy) "
        "are often disproved by later Slack messages, Zoom quotes, or Tier 2 Docs. Check the FULL "
        "timeline before assigning root cause or SLA exclusion verdicts.\n"
        "3. GROUNDED CITATIONS ONLY: Every milestone, root cause, exclusion check, and discrepancy "
        "MUST cite exact event_ids present in the event log (e.g., 'dd-014', 'slack-004'). "
        "NEVER fabricate an event_id.\n"
        "4. COMPLETE EXCLUSION COVERAGE: Evaluate EVERY exclusion listed in the SLA contract "
        "with verdict in {'applies', 'ruled_out', 'needs_review'}.\n"
        "5. DO NOT RECOMPUTE SLA MATH: Deterministic SLA numbers are already provided.\n\n"
        "REQUIRED JSON SCHEMA:\n"
        "{\n"
        '  "root_cause_summary": "string",\n'
        '  "root_cause_citations": ["event_id"],\n'
        '  "ruled_out_hypotheses": ["string"],\n'
        '  "business_impact_summary": "string",\n'
        '  "action_items": ["string"],\n'
        '  "milestones": [\n'
        '    {"milestone_id": "ms-1", "phase": "first_symptom|outage_start|detected|vendor_ack|mitigated|resolved", '
        '"timestamp_utc": "ISO-8601Z", "summary": "string", "cited_event_ids": ["event_id"], "confidence": 0.0-1.0}\n'
        "  ],\n"
        '  "exclusion_checks": [\n'
        '    {"exclusion_clause": "string", "verdict": "applies|ruled_out|needs_review", '
        '"rationale": "string", "cited_event_ids": ["event_id"], "confidence": 0.0-1.0}\n'
        "  ],\n"
        '  "discrepancies": [\n'
        '    {"topic": "timestamp|root_cause|scope", "description": "string", '
        '"resolution_basis": "string", "cited_event_ids": ["event_id"]}\n'
        "  ]\n"
        "}"
    )

    user_prompt = (
        f"INCIDENT METADATA:\n"
        f"- incident_id: {incident_meta.get('incident_id')}\n"
        f"- title: {incident_meta.get('title')}\n"
        f"- vendor: {contract.vendor_name}\n"
        f"- service: {contract.service_name}\n"
        f"- region: {incident_meta.get('region')}\n\n"
        f"PRE-COMPUTED DETERMINISTIC SLA METRICS (DO NOT ALTER):\n"
        f"- qualifying_downtime_minutes: {sla_evaluation.qualifying_downtime_minutes}\n"
        f"- degraded_non_qualifying_minutes: {sla_evaluation.degraded_non_qualifying_minutes}\n"
        f"- total_impact_minutes: {sla_evaluation.total_impact_minutes}\n"
        f"- achieved_uptime_pct: {sla_evaluation.achieved_uptime_pct}%\n"
        f"- sla_breached: {sla_evaluation.sla_breached}\n\n"
        f"SLA EXCLUSIONS TO EVALUATE (JSON):\n"
        f"{json.dumps(contract.exclusions)}\n\n"
        f"CHRONOLOGICAL NORMALIZED EVENT LOG:\n"
        f"{format_event_log_for_prompt(events)}\n"
    )
    return system_prompt, user_prompt


class MockLLMClient:
    """Deterministic offline LLM adapter that inspects the formatted event log.

    Demonstrates the exact structured JSON output contract without requiring
    network access or API keys. Parses event_ids directly from the prompt so
    citations remain grounded in whatever events were ingested.
    """

    def _parse_prompt_events(self, user_prompt: str) -> List[Dict[str, str]]:
        parsed: List[Dict[str, str]] = []
        for line in user_prompt.splitlines():
            m = EVENT_LINE_RE.match(line.strip())
            if m:
                parsed.append(m.groupdict())
        return parsed

    def _find_first(
        self,
        events: List[Dict[str, str]],
        source: Optional[str] = None,
        contains: Optional[str] = None,
    ) -> Optional[Dict[str, str]]:
        for ev in events:
            if source and ev["source"] != source:
                continue
            if contains and contains.lower() not in ev["content"].lower():
                continue
            return ev
        return None

    def _extract_exclusions_list(self, user_prompt: str) -> List[str]:
        marker = "SLA EXCLUSIONS TO EVALUATE (JSON):"
        if marker not in user_prompt:
            return []
        after = user_prompt.split(marker, 1)[1].strip().splitlines()[0]
        return list(json.loads(after))

    def extract_incident_json(self, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
        del system_prompt
        events = self._parse_prompt_events(user_prompt)
        exclusions = self._extract_exclusions_list(user_prompt)

        # Detect customer-misconfiguration archetype (e.g., INC-2026-1215)
        if self._find_first(events, contains="Terraform PR #4821"):
            return self._extract_customer_misconfig_scenario(events, exclusions)

        # Detect short within-SLA Redis host failover archetype (e.g., INC-2026-1222)
        if self._find_first(events, contains="Managed Redis"):
            return self._extract_redis_non_breach_scenario(events, exclusions)

        # Default: Managed Postgres regional failover breach archetype (INC-2026-1208)
        # Locate real event records dynamically by content & source
        dd_warn = self._find_first(events, source="datadog", contains="[WARN]")
        dd_first_qual = self._find_first(events, source="datadog", contains="error_rate=34.00%")
        dd_alert = self._find_first(events, source="datadog", contains="[ALERT]")
        dd_ok = self._find_first(events, source="datadog", contains="[OK]")
        pd_trigger = self._find_first(events, source="pagerduty", contains="TRIGGER")
        pd_resolve = self._find_first(events, source="pagerduty", contains="RESOLVE")

        slack_deploy_q = self._find_first(events, source="slack", contains="v2.14.3")
        slack_deploy_cleared = self._find_first(events, source="slack", contains="NOT our deploy")
        slack_vendor_ack = self._find_first(events, source="slack", contains="Status Update")
        slack_failover_bug = self._find_first(events, source="slack", contains="control-plane lock")
        slack_promoted = self._find_first(events, source="slack", contains="Standby promoted")

        zoom_guess = self._find_first(events, source="zoom", contains="14:15 UTC")
        zoom_cleared = self._find_first(events, source="zoom", contains="strictly static CSS")
        zoom_impact = self._find_first(events, source="zoom", contains="18,000")
        zoom_multiaz = self._find_first(events, source="zoom", contains="Multi-AZ setup is completely valid")
        zoom_recovered = self._find_first(events, source="zoom", contains="Manual failover to us-east-1c just finished")

        gdoc_audit = self._find_first(events, source="gdoc", contains="Multi-AZ mode")
        gdoc_rca = self._find_first(events, source="gdoc", contains="Ticket #88412")
        gdoc_impact = self._find_first(events, source="gdoc", contains="Action items")

        fallback_id = events[0]["event_id"]

        def ids(*items: Optional[Dict[str, str]]) -> List[str]:
            found = [item["event_id"] for item in items if item is not None]
            return found or [fallback_id]

        milestones = [
            {
                "milestone_id": "ms-1",
                "phase": "first_symptom",
                "timestamp_utc": (dd_warn or events[0])["ts"],
                "summary": "Datadog detected elevated Postgres connection timeouts (>2%) in us-east-1b.",
                "cited_event_ids": ids(dd_warn),
                "confidence": 0.98,
            },
            {
                "milestone_id": "ms-2",
                "phase": "outage_start",
                "timestamp_utc": (dd_first_qual or dd_alert or events[0])["ts"],
                "summary": "Checkout DB 5xx error rate surged to 34.0%, crossing the 5% contractual SLA unavailability threshold.",
                "cited_event_ids": ids(dd_first_qual, dd_alert),
                "confidence": 0.99,
            },
            {
                "milestone_id": "ms-3",
                "phase": "detected",
                "timestamp_utc": (pd_trigger or dd_alert or events[0])["ts"],
                "summary": "PagerDuty SEV-1 triggered from Datadog critical monitor and acknowledged by primary on-call.",
                "cited_event_ids": ids(pd_trigger, dd_alert),
                "confidence": 0.99,
            },
            {
                "milestone_id": "ms-4",
                "phase": "vendor_ack",
                "timestamp_utc": (slack_vendor_ack or gdoc_rca or events[0])["ts"],
                "summary": "CloudVendorX publicly acknowledged Managed Postgres elevated errors in us-east-1b (18 minutes after first Datadog symptom).",
                "cited_event_ids": ids(slack_vendor_ack, zoom_cleared),
                "confidence": 0.95,
            },
            {
                "milestone_id": "ms-5",
                "phase": "mitigated",
                "timestamp_utc": (zoom_recovered or slack_promoted or dd_ok or events[-1])["ts"],
                "summary": "CloudVendorX SREs completed manual failover to standby node in us-east-1c; error rates dropped rapidly.",
                "cited_event_ids": ids(zoom_recovered, slack_promoted),
                "confidence": 0.96,
            },
            {
                "milestone_id": "ms-6",
                "phase": "resolved",
                "timestamp_utc": (pd_resolve or dd_ok or events[-1])["ts"],
                "summary": "Datadog critical monitor returned OK and PagerDuty SEV-1 was resolved with traffic stable on us-east-1c.",
                "cited_event_ids": ids(dd_ok, pd_resolve),
                "confidence": 0.99,
            },
        ]

        exclusion_checks: List[Dict[str, Any]] = []
        for clause in exclusions:
            if clause == "customer_misconfiguration":
                exclusion_checks.append(
                    {
                        "exclusion_clause": clause,
                        "verdict": "ruled_out",
                        "rationale": (
                            "Although an engineer initially questioned release v2.14.3 (13:55 UTC) in Slack, "
                            "git audit and Tier 2 investigation notes confirmed v2.14.3 only changed static frontend CSS "
                            "with zero database configuration or schema changes. Vendor Ticket #88412 confirmed a CloudVendorX-side failure."
                        ),
                        "cited_event_ids": ids(slack_deploy_q, slack_deploy_cleared, zoom_cleared, gdoc_audit, gdoc_rca),
                        "confidence": 0.97,
                    }
                )
            elif clause == "scheduled_maintenance":
                exclusion_checks.append(
                    {
                        "exclusion_clause": clause,
                        "verdict": "ruled_out",
                        "rationale": (
                            "CloudVendorX Support explicitly confirmed on Ticket #88412 and during the SEV-1 bridge "
                            "that no scheduled maintenance window was active during the outage."
                        ),
                        "cited_event_ids": ids(zoom_multiaz, gdoc_rca),
                        "confidence": 0.98,
                    }
                )
            elif clause == "single_az_deployment":
                exclusion_checks.append(
                    {
                        "exclusion_clause": clause,
                        "verdict": "ruled_out",
                        "rationale": (
                            "Production cluster checkout-db-primary was verified to run in Multi-AZ mode across "
                            "us-east-1b (primary) and us-east-1c (synchronous standby), meeting SLA eligibility requirements."
                        ),
                        "cited_event_ids": ids(gdoc_audit, zoom_multiaz),
                        "confidence": 0.98,
                    }
                )
            elif clause == "force_majeure":
                exclusion_checks.append(
                    {
                        "exclusion_clause": clause,
                        "verdict": "ruled_out",
                        "rationale": (
                            "Outage was caused by an internal AZ network partition and a CloudVendorX control-plane "
                            "lease software bug; vendor confirmed no force majeure event occurred."
                        ),
                        "cited_event_ids": ids(gdoc_rca, slack_failover_bug),
                        "confidence": 0.96,
                    }
                )
            else:
                exclusion_checks.append(
                    {
                        "exclusion_clause": clause,
                        "verdict": "needs_review",
                        "rationale": f"No explicit evidence found for clause '{clause}'; human verification required.",
                        "cited_event_ids": [fallback_id],
                        "confidence": 0.50,
                    }
                )

        discrepancies: List[Dict[str, Any]] = []
        if dd_warn and zoom_guess:
            discrepancies.append(
                {
                    "topic": "timestamp",
                    "description": (
                        "Zoom participant (Devon Park) verbally estimated outage start around 14:15 UTC, "
                        "whereas Datadog recorded first connection-timeout warnings at 14:03:12 UTC and "
                        "SLA-threshold breach (>5% errors) starting in the 14:05:00 UTC bucket (~10–12 min earlier)."
                    ),
                    "resolution_basis": "Tier 1 telemetry (Datadog) overrides Tier 3 verbal Zoom estimate.",
                    "cited_event_ids": ids(dd_warn, dd_first_qual, zoom_guess),
                }
            )
        if slack_deploy_q and slack_deploy_cleared:
            discrepancies.append(
                {
                    "topic": "root_cause",
                    "description": (
                        "Early Slack and Zoom messages hypothesized that internal release v2.14.3 (13:55 UTC) "
                        "caused the outage, conflicting with later git audit and vendor confirmation of a "
                        "us-east-1b network partition and Multi-AZ control-plane lock bug."
                    ),
                    "resolution_basis": "Chronological audit + Tier 2 Docs & Vendor Ticket #88412 override early Tier 3 speculation.",
                    "cited_event_ids": ids(slack_deploy_q, zoom_guess, slack_deploy_cleared, gdoc_audit, gdoc_rca),
                }
            )

        return {
            "root_cause_summary": (
                "An unscheduled internal CloudVendorX network partition in us-east-1b isolated the primary "
                "Managed Postgres node, and a CloudVendorX control-plane lease bug prevented automatic "
                "Multi-AZ failover until vendor SREs manually promoted the standby in us-east-1c (Ticket #88412)."
            ),
            "root_cause_citations": ids(slack_vendor_ack, slack_failover_bug, gdoc_rca),
            "ruled_out_hypotheses": [
                "Internal release v2.14.3 (13:55 UTC) — verified to contain only static frontend CSS changes with zero database or connection-pool modifications."
            ],
            "business_impact_summary": (
                "Approximately 18,000 failed checkout attempts and ~$95,000 in delayed or at-risk GMV "
                "across 55 minutes of customer-facing impact (45 minutes severe outage + 10 minutes degraded service)."
            ),
            "action_items": [
                "Submit CloudVendorX SLA 10% service credit claim referencing Ticket #88412 and Datadog 5-minute error buckets before the 30-day deadline.",
                "Implement a synthetic cross-AZ read-only circuit breaker in Checkout API to degrade gracefully during primary DB stalls.",
                "Obtain formal CloudVendorX RCA for the Multi-AZ control-plane lease bug and test cross-region disaster recovery runbook.",
            ],
            "milestones": milestones,
            "exclusion_checks": exclusion_checks,
            "discrepancies": discrepancies,
        }

    def _extract_customer_misconfig_scenario(
        self, events: List[Dict[str, str]], exclusions: List[str]
    ) -> Dict[str, Any]:
        dd_first_qual = self._find_first(events, source="datadog", contains="error_rate=48.00%")
        dd_alert = self._find_first(events, source="datadog", contains="[ALERT]")
        dd_ok = self._find_first(events, source="datadog", contains="[OK]")
        pd_trigger = self._find_first(events, source="pagerduty", contains="TRIGGER")
        pd_resolve = self._find_first(events, source="pagerduty", contains="RESOLVE")
        slack_blame = self._find_first(events, source="slack", contains="dropping all backends")
        slack_vendor = self._find_first(events, source="slack", contains="100% healthy")
        slack_found = self._find_first(events, source="slack", contains="Terraform PR #4821")
        slack_rollback = self._find_first(events, source="slack", contains="rollback of PR #4821")
        zoom_guess = self._find_first(events, source="zoom", contains="19:20 UTC")
        zoom_confirm = self._find_first(events, source="zoom", contains="18:58 Terraform PR #4821")
        zoom_impact = self._find_first(events, source="zoom", contains="42,000")
        gdoc_rca = self._find_first(events, source="gdoc", contains="Root Cause Confirmation")
        gdoc_actions = self._find_first(events, source="gdoc", contains="Action items")
        fallback_id = events[0]["event_id"]

        def ids(*items: Optional[Dict[str, str]]) -> List[str]:
            found = [item["event_id"] for item in items if item is not None]
            return found or [fallback_id]

        milestones = [
            {
                "milestone_id": "ms-1",
                "phase": "first_symptom",
                "timestamp_utc": (dd_first_qual or dd_alert or events[0])["ts"],
                "summary": "Datadog recorded 48.0% HTTP 502 error rate on api-ingress-us-west-2 immediately after Terraform PR #4821 merged.",
                "cited_event_ids": ids(dd_first_qual, dd_alert),
                "confidence": 0.99,
            },
            {
                "milestone_id": "ms-2",
                "phase": "outage_start",
                "timestamp_utc": (dd_first_qual or dd_alert or events[0])["ts"],
                "summary": "HTTP 502 rate crossed 5% threshold across us-west-2 ingress targets.",
                "cited_event_ids": ids(dd_first_qual, dd_alert),
                "confidence": 0.99,
            },
            {
                "milestone_id": "ms-3",
                "phase": "detected",
                "timestamp_utc": (pd_trigger or dd_alert or events[0])["ts"],
                "summary": "PagerDuty SEV-1 triggered and acknowledged by SRE on-call.",
                "cited_event_ids": ids(pd_trigger, dd_alert),
                "confidence": 0.99,
            },
            {
                "milestone_id": "ms-4",
                "phase": "vendor_ack",
                "timestamp_utc": (slack_vendor or events[0])["ts"],
                "summary": "CloudVendorY support confirmed load balancers were 100% healthy and backend targets were returning 404 on /healthz-v2.",
                "cited_event_ids": ids(slack_vendor),
                "confidence": 0.98,
            },
            {
                "milestone_id": "ms-5",
                "phase": "mitigated",
                "timestamp_utc": (slack_rollback or dd_ok or events[-1])["ts"],
                "summary": "Internal SRE rolled back Terraform PR #4821, restoring /healthz target health.",
                "cited_event_ids": ids(slack_rollback, dd_ok),
                "confidence": 0.98,
            },
            {
                "milestone_id": "ms-6",
                "phase": "resolved",
                "timestamp_utc": (pd_resolve or dd_ok or events[-1])["ts"],
                "summary": "502 errors dropped to 0.2% baseline and PagerDuty SEV-1 was resolved.",
                "cited_event_ids": ids(dd_ok, pd_resolve),
                "confidence": 0.99,
            },
        ]

        exclusion_checks: List[Dict[str, Any]] = []
        for clause in exclusions:
            if clause == "customer_misconfiguration":
                exclusion_checks.append(
                    {
                        "exclusion_clause": clause,
                        "verdict": "applies",
                        "rationale": (
                            "Internal Terraform PR #4821 (merged 18:58 UTC) introduced a typo changing the "
                            "Ingress healthcheck path from /healthz to non-existent /healthz-v2, causing all "
                            "healthy pods to fail health checks. CloudVendorY infrastructure had zero faults."
                        ),
                        "cited_event_ids": ids(slack_vendor, slack_found, zoom_confirm, gdoc_rca),
                        "confidence": 0.99,
                    }
                )
            elif clause == "scheduled_maintenance":
                exclusion_checks.append(
                    {
                        "exclusion_clause": clause,
                        "verdict": "ruled_out",
                        "rationale": "Investigation notes confirmed no scheduled maintenance window was active.",
                        "cited_event_ids": ids(gdoc_rca),
                        "confidence": 0.97,
                    }
                )
            elif clause == "force_majeure":
                exclusion_checks.append(
                    {
                        "exclusion_clause": clause,
                        "verdict": "ruled_out",
                        "rationale": "Confirmed internal configuration change; no force majeure event occurred.",
                        "cited_event_ids": ids(gdoc_rca),
                        "confidence": 0.97,
                    }
                )
            else:
                exclusion_checks.append(
                    {
                        "exclusion_clause": clause,
                        "verdict": "needs_review",
                        "rationale": f"No explicit evidence for clause '{clause}'.",
                        "cited_event_ids": [fallback_id],
                        "confidence": 0.50,
                    }
                )

        discrepancies = [
            {
                "topic": "timestamp",
                "description": (
                    "Zoom participant (Jordan Lee) estimated start around 19:20 UTC (~30m impact), "
                    "whereas Datadog recorded 48% 502s starting at 19:00 UTC across 60 minutes."
                ),
                "resolution_basis": "Tier 1 telemetry (Datadog) overrides Tier 3 verbal Zoom estimate.",
                "cited_event_ids": ids(dd_first_qual, zoom_guess, zoom_confirm),
            },
            {
                "topic": "root_cause",
                "description": (
                    "Initial Slack report blamed CloudVendorY load balancers for dropping backends, "
                    "but CloudVendorY support diagnostics and Terraform audit proved internal PR #4821 caused 404 health checks."
                ),
                "resolution_basis": "Tier 2 RCA doc and rollback proof override initial Tier 3 speculation.",
                "cited_event_ids": ids(slack_blame, slack_vendor, slack_found, gdoc_rca),
            },
        ]

        return {
            "root_cause_summary": (
                "Internal customer misconfiguration: Terraform PR #4821 (18:58 UTC) changed the Kubernetes "
                "Ingress healthcheck path from /healthz to non-existent /healthz-v2, causing CloudVendorY "
                "load balancers to drain all healthy backends until the PR was reverted."
            ),
            "root_cause_citations": ids(slack_found, slack_rollback, gdoc_rca),
            "ruled_out_hypotheses": [
                "CloudVendorY Managed Load Balancer regional outage — CloudVendorY control plane was 100% healthy and behaved as configured."
            ],
            "business_impact_summary": (
                "Approximately 42,000 failed API requests (~$60,000 in delayed partner orders) over 60 minutes. "
                "Because the customer_misconfiguration exclusion applies, no vendor SLA credit claim should be filed."
            ),
            "action_items": [
                "Add CI integration test validating Ingress healthcheck paths return HTTP 200 before Terraform apply.",
                "Require staging canary soak before promoting production load-balancer config changes.",
                "Close CloudVendorY Ticket #CVY-5521 without filing an SLA credit claim.",
            ],
            "milestones": milestones,
            "exclusion_checks": exclusion_checks,
            "discrepancies": discrepancies,
        }

    def _extract_redis_non_breach_scenario(
        self, events: List[Dict[str, str]], exclusions: List[str]
    ) -> Dict[str, Any]:
        dd_first_qual = self._find_first(events, source="datadog", contains="error_rate=24.00%")
        dd_alert = self._find_first(events, source="datadog", contains="[ALERT]")
        dd_ok = self._find_first(events, source="datadog", contains="[OK]")
        pd_trigger = self._find_first(events, source="pagerduty", contains="TRIGGER")
        pd_resolve = self._find_first(events, source="pagerduty", contains="RESOLVE")
        slack_vendor = self._find_first(events, source="slack", contains="Status Update")
        slack_recovered = self._find_first(events, source="slack", contains="Automatic failover")
        gdoc_rca = self._find_first(events, source="gdoc", contains="hardware fault")
        fallback_id = events[0]["event_id"]

        def ids(*items: Optional[Dict[str, str]]) -> List[str]:
            found = [item["event_id"] for item in items if item is not None]
            return found or [fallback_id]

        milestones = [
            {
                "milestone_id": "ms-1",
                "phase": "first_symptom",
                "timestamp_utc": (dd_first_qual or dd_alert or events[0])["ts"],
                "summary": "Datadog recorded 24.0% error rate on Managed Redis shard-02 in eu-central-1.",
                "cited_event_ids": ids(dd_first_qual, dd_alert),
                "confidence": 0.99,
            },
            {
                "milestone_id": "ms-2",
                "phase": "outage_start",
                "timestamp_utc": (dd_first_qual or dd_alert or events[0])["ts"],
                "summary": "Redis shard-02 exceeded 5% error threshold during host hardware fault.",
                "cited_event_ids": ids(dd_first_qual, dd_alert),
                "confidence": 0.99,
            },
            {
                "milestone_id": "ms-3",
                "phase": "detected",
                "timestamp_utc": (pd_trigger or dd_alert or events[0])["ts"],
                "summary": "PagerDuty SEV-2 triggered and acknowledged by EU on-call engineer.",
                "cited_event_ids": ids(pd_trigger, dd_alert),
                "confidence": 0.99,
            },
            {
                "milestone_id": "ms-4",
                "phase": "vendor_ack",
                "timestamp_utc": (slack_vendor or gdoc_rca or events[0])["ts"],
                "summary": "CloudVendorX posted status update confirming host hardware fault in eu-central-1a.",
                "cited_event_ids": ids(slack_vendor),
                "confidence": 0.97,
            },
            {
                "milestone_id": "ms-5",
                "phase": "mitigated",
                "timestamp_utc": (slack_recovered or dd_ok or events[-1])["ts"],
                "summary": "Automatic replica failover to eu-central-1b completed and latency stabilized.",
                "cited_event_ids": ids(slack_recovered, dd_ok),
                "confidence": 0.98,
            },
            {
                "milestone_id": "ms-6",
                "phase": "resolved",
                "timestamp_utc": (pd_resolve or dd_ok or events[-1])["ts"],
                "summary": "Datadog monitor returned OK and PagerDuty incident was resolved.",
                "cited_event_ids": ids(dd_ok, pd_resolve),
                "confidence": 0.99,
            },
        ]

        exclusion_checks = [
            {
                "exclusion_clause": clause,
                "verdict": "ruled_out",
                "rationale": (
                    "CloudVendorX confirmed an unscheduled physical host hardware fault in eu-central-1a; "
                    f"investigation notes confirmed '{clause}' did not apply."
                ),
                "cited_event_ids": ids(slack_vendor, gdoc_rca),
                "confidence": 0.96,
            }
            for clause in exclusions
        ]

        return {
            "root_cause_summary": (
                "An unscheduled CloudVendorX physical compute host hardware fault in eu-central-1a impacted "
                "Managed Redis shard-02 until automatic replica failover promoted the standby in eu-central-1b."
            ),
            "root_cause_citations": ids(slack_vendor, gdoc_rca),
            "ruled_out_hypotheses": [
                "Recent internal application deployment — no internal deploys occurred prior to the outage."
            ],
            "business_impact_summary": (
                "Brief session cache misses triggered ~3,200 user re-logins across 20 minutes of total impact "
                "(15 minutes qualifying downtime + 5 minutes degraded), staying within the 99.95% monthly SLA budget."
            ),
            "action_items": [
                "Tune application Redis client reconnect backoff from 5s to 1s to speed up failover absorption.",
                "Track cumulative December eu-central-1 Redis downtime against the remaining 7.3-minute monthly SLA budget.",
            ],
            "milestones": milestones,
            "exclusion_checks": exclusion_checks,
            "discrepancies": [],
        }


def _strip_markdown_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return cleaned


def _post_json_with_retry(
    url: str,
    headers: Dict[str, str],
    payload: Dict[str, Any],
    timeout_seconds: int = 45,
    max_attempts: int = 3,
) -> Dict[str, Any]:
    """HTTP JSON POST using stdlib urllib with exponential backoff on 429/5xx."""
    body = json.dumps(payload).encode("utf-8")
    last_exc: Optional[Exception] = None

    for attempt in range(max_attempts):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in (429, 500, 502, 503, 504) and attempt < max_attempts - 1:
                time.sleep(2 ** attempt)
                continue
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"LLM API HTTP {exc.code}: {detail[:300]}") from exc
        except urllib.error.URLError as exc:
            last_exc = exc
            if attempt < max_attempts - 1:
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError(f"LLM API network error: {exc}") from exc

    raise RuntimeError(f"LLM API call failed after {max_attempts} attempts: {last_exc}")


class GeminiLLMClient:
    """Zero-dependency live adapter for the Google Gemini REST API (temperature=0.0)."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "gemini-2.5-flash",
    ) -> None:
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY")
        if not self.api_key:
            raise ValueError(
                "GeminiLLMClient requires GEMINI_API_KEY environment variable or explicit api_key."
            )
        self.model = model

    def extract_incident_json(self, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={self.api_key}"
        )
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            },
        }
        data = _post_json_with_retry(
            url,
            headers={"Content-Type": "application/json"},
            payload=payload,
        )
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(_strip_markdown_fences(text))


class OpenAILLMClient:
    """Zero-dependency live adapter for OpenAI-compatible Chat Completions (temperature=0.0)."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "gpt-4o-mini",
        base_url: str = "https://api.openai.com/v1",
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY")
        if not self.api_key:
            raise ValueError(
                "OpenAILLMClient requires OPENAI_API_KEY environment variable or explicit api_key."
            )
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.extra_headers = dict(extra_headers or {})

    def extract_incident_json(self, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            **self.extra_headers,
        }
        data = _post_json_with_retry(url, headers=headers, payload=payload)
        text = data["choices"][0]["message"]["content"]
        return json.loads(_strip_markdown_fences(text))


class LiteLLMClient(OpenAILLMClient):
    """Governed plug-and-play LLM adapter routing through platform/litellm Proxy.

    Reads LITELLM_BASE_URL, LITELLM_API_KEY, and LLM_MODEL_ALIAS from the environment
    so app containers never hold raw vendor master keys and models can be swapped
    declaratively in platform/litellm/litellm-config.yaml.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        project_name: str = "sla-analyzer",
        pipeline_stage: str = "incident-extraction",
    ) -> None:
        resolved_key = api_key or os.environ.get("LITELLM_API_KEY")
        if not resolved_key:
            raise ValueError(
                "LiteLLMClient requires LITELLM_API_KEY environment variable or explicit api_key."
            )
        resolved_base = base_url or os.environ.get("LITELLM_BASE_URL", "http://localhost:4000/v1")
        resolved_model = model or os.environ.get("LLM_MODEL_ALIAS", "sla-fast-extract")
        super().__init__(
            api_key=resolved_key,
            model=resolved_model,
            base_url=resolved_base,
            extra_headers={
                "x-litellm-project": project_name,
                "x-litellm-stage": pipeline_stage,
            },
        )


def create_llm_client(provider: str = "mock", model: Optional[str] = None) -> LLMClient:
    """Factory returning the configured LLMClient adapter ('mock', 'litellm', 'gemini', or 'openai')."""
    normalized = provider.strip().lower()
    if normalized == "mock":
        return MockLLMClient()
    if normalized == "litellm":
        return LiteLLMClient(model=model)
    if normalized == "gemini":
        return GeminiLLMClient(model=model or "gemini-2.5-flash")
    if normalized == "openai":
        return OpenAILLMClient(model=model or "gpt-4o-mini")
    raise ValueError(
        f"Unsupported LLM provider '{provider}'. Choose from: mock, litellm, gemini, openai."
    )
