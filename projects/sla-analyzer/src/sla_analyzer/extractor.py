"""Timeline reconstruction, fact extraction & citation verification gate (ER-3 & ER-4).

Executes the LLM extraction adapter, enforces strict post-generation verification
(citation referential integrity, exclusion clause completeness, self-correcting
retry loop), reconciles exclusion verdicts with deterministic SLA math, and
computes human-in-the-loop escalation flags.
"""

from __future__ import annotations

from typing import Any, Dict, List, Set

from sla_analyzer.ingestion import IngestionResult
from sla_analyzer.llm_client import LLMClient, build_extraction_prompts
from sla_analyzer.models import (
    Discrepancy,
    ExclusionCheck,
    ExclusionVerdict,
    IncidentViewpoint,
    MilestonePhase,
    NormalizedEvent,
    SLAContract,
    SLAEvaluation,
    TimelineMilestone,
    parse_utc,
)
from sla_analyzer.sla_engine import apply_exclusion_outcome

MIN_AUTO_APPROVE_CONFIDENCE = 0.80


class ExtractionValidationError(ValueError):
    """Raised when LLM output violates structural or completeness contracts."""


class CitationVerificationError(ExtractionValidationError):
    """Raised when LLM output cites event_ids not present in the ingested event log."""

    def __init__(self, invalid_ids: List[str]) -> None:
        self.invalid_ids = sorted(set(invalid_ids))
        super().__init__(
            f"Hallucinated or unknown cited event_ids detected: {self.invalid_ids}"
        )


def _check_citations(cited_ids: List[str], valid_ids: Set[str], context: str) -> None:
    if not cited_ids:
        raise ExtractionValidationError(f"Missing required citations for {context}")
    invalid = [cid for cid in cited_ids if cid not in valid_ids]
    if invalid:
        raise CitationVerificationError(invalid)


def verify_and_parse_extraction(
    raw_json: Dict[str, Any],
    event_index: Dict[str, NormalizedEvent],
    contract: SLAContract,
) -> Dict[str, Any]:
    """Deterministic post-generation verification gate (ER-4).

    Validates:
      1. Every cited event_id exists in the normalized event log (zero hallucinations).
      2. Every exclusion listed in SLAContract is evaluated.
      3. All milestone timestamps parse cleanly as timezone-aware UTC.
    """
    valid_ids = set(event_index.keys())

    # 1. Verify root cause citations
    root_cause_citations = list(raw_json.get("root_cause_citations", []))
    _check_citations(root_cause_citations, valid_ids, "root_cause_summary")

    # 2. Verify & construct TimelineMilestones
    raw_milestones = raw_json.get("milestones", [])
    if not raw_milestones:
        raise ExtractionValidationError("LLM output must contain at least one timeline milestone.")

    milestones: List[TimelineMilestone] = []
    for ms in raw_milestones:
        cited = list(ms.get("cited_event_ids", []))
        _check_citations(cited, valid_ids, f"milestone:{ms.get('milestone_id')}")
        milestones.append(
            TimelineMilestone(
                milestone_id=str(ms["milestone_id"]),
                phase=MilestonePhase(ms["phase"]),
                timestamp_utc=parse_utc(ms["timestamp_utc"]),
                summary=str(ms["summary"]),
                cited_event_ids=cited,
                confidence=float(ms.get("confidence", 1.0)),
            )
        )
    milestones.sort(key=lambda m: m.timestamp_utc)

    # 3. Verify & construct ExclusionChecks + enforce full SLA exclusion coverage
    raw_exclusions = raw_json.get("exclusion_checks", [])
    exclusion_checks: List[ExclusionCheck] = []
    seen_clauses: Set[str] = set()
    for ex in raw_exclusions:
        clause = str(ex["exclusion_clause"])
        cited = list(ex.get("cited_event_ids", []))
        _check_citations(cited, valid_ids, f"exclusion_check:{clause}")
        seen_clauses.add(clause)
        exclusion_checks.append(
            ExclusionCheck(
                exclusion_clause=clause,
                verdict=ExclusionVerdict(ex["verdict"]),
                rationale=str(ex["rationale"]),
                cited_event_ids=cited,
                confidence=float(ex.get("confidence", 1.0)),
            )
        )

    missing_clauses = [c for c in contract.exclusions if c not in seen_clauses]
    if missing_clauses:
        raise ExtractionValidationError(
            f"Incomplete SLA exclusion analysis; missing required clauses: {missing_clauses}"
        )

    # 4. Verify & construct Discrepancies
    discrepancies: List[Discrepancy] = []
    for disc in raw_json.get("discrepancies", []):
        cited = list(disc.get("cited_event_ids", []))
        _check_citations(cited, valid_ids, f"discrepancy:{disc.get('topic')}")
        discrepancies.append(
            Discrepancy(
                topic=str(disc["topic"]),
                description=str(disc["description"]),
                resolution_basis=str(disc["resolution_basis"]),
                cited_event_ids=cited,
            )
        )

    return {
        "root_cause_summary": str(raw_json["root_cause_summary"]),
        "root_cause_citations": root_cause_citations,
        "ruled_out_hypotheses": [str(h) for h in raw_json.get("ruled_out_hypotheses", [])],
        "business_impact_summary": str(raw_json["business_impact_summary"]),
        "action_items": [str(a) for a in raw_json.get("action_items", [])],
        "milestones": milestones,
        "exclusion_checks": exclusion_checks,
        "discrepancies": discrepancies,
    }


def _evaluate_review_flags(
    milestones: List[TimelineMilestone],
    exclusion_checks: List[ExclusionCheck],
    discrepancies: List[Discrepancy],
    ingestion_warnings: List[str],
) -> List[str]:
    """Compute explicit human-in-the-loop review triggers (ER-4)."""
    reasons: List[str] = []

    for warning in ingestion_warnings:
        reasons.append(f"Partial-source ingestion warning: {warning}")

    for ex in exclusion_checks:
        if ex.verdict == ExclusionVerdict.NEEDS_REVIEW:
            reasons.append(f"SLA exclusion '{ex.exclusion_clause}' marked NEEDS_REVIEW.")
        elif ex.verdict == ExclusionVerdict.APPLIES:
            reasons.append(
                f"SLA exclusion '{ex.exclusion_clause}' marked APPLIES (blocks vendor credit)."
            )
        if ex.confidence < MIN_AUTO_APPROVE_CONFIDENCE:
            reasons.append(
                f"Low confidence ({ex.confidence:.2f}) on exclusion check '{ex.exclusion_clause}'."
            )

    for ms in milestones:
        if ms.confidence < MIN_AUTO_APPROVE_CONFIDENCE:
            reasons.append(
                f"Low confidence ({ms.confidence:.2f}) on timeline milestone '{ms.milestone_id}' ({ms.phase.value})."
            )

    for disc in discrepancies:
        if disc.topic == "timestamp":
            reasons.append(
                f"Audit note: cross-source timestamp discrepancy resolved ({disc.resolution_basis})."
            )

    return reasons


def extract_and_verify_viewpoint(
    ingestion_result: IngestionResult,
    contract: SLAContract,
    sla_evaluation: SLAEvaluation,
    llm_client: LLMClient,
    max_retries: int = 1,
) -> IncidentViewpoint:
    """Run LLM extraction with self-correcting verification retry and build canonical IR."""
    system_prompt, base_user_prompt = build_extraction_prompts(
        incident_meta=ingestion_result.incident_meta,
        events=ingestion_result.events,
        contract=contract,
        sla_evaluation=sla_evaluation,
    )

    user_prompt = base_user_prompt
    last_error: Exception | None = None

    for attempt in range(max_retries + 1):
        raw_json = llm_client.extract_incident_json(system_prompt, user_prompt)
        try:
            verified = verify_and_parse_extraction(
                raw_json=raw_json,
                event_index=ingestion_result.event_index,
                contract=contract,
            )
            break
        except ExtractionValidationError as exc:
            last_error = exc
            if attempt >= max_retries:
                raise
            # Self-correcting feedback loop: feed exact deterministic verifier error back to LLM
            user_prompt = (
                f"{base_user_prompt}\n\n"
                f"PREVIOUS RESPONSE FAILED VALIDATION WITH ERROR:\n{exc}\n"
                f"Please correct your JSON response using ONLY valid event_ids from the log "
                f"and covering ALL required SLA exclusion clauses."
            )
    else:  # pragma: no cover - defensive guard
        assert last_error is not None
        raise last_error

    # Reconcile verified exclusion verdicts with deterministic SLA math
    final_sla = apply_exclusion_outcome(sla_evaluation, verified["exclusion_checks"])

    review_reasons = _evaluate_review_flags(
        milestones=verified["milestones"],
        exclusion_checks=verified["exclusion_checks"],
        discrepancies=verified["discrepancies"],
        ingestion_warnings=ingestion_result.warnings,
    )

    meta = ingestion_result.incident_meta
    return IncidentViewpoint(
        incident_id=meta["incident_id"],
        title=meta.get("title", meta["incident_id"]),
        vendor_name=contract.vendor_name,
        service_name=contract.service_name,
        region=meta.get("region", "unknown"),
        root_cause_summary=verified["root_cause_summary"],
        root_cause_citations=verified["root_cause_citations"],
        ruled_out_hypotheses=verified["ruled_out_hypotheses"],
        business_impact_summary=verified["business_impact_summary"],
        action_items=verified["action_items"],
        milestones=verified["milestones"],
        exclusion_checks=verified["exclusion_checks"],
        discrepancies=verified["discrepancies"],
        sla_evaluation=final_sla,
        requires_human_review=bool(review_reasons),
        review_reasons=review_reasons,
    )
