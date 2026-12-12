"""Core domain models mirroring docs/DATA_MODEL.md and docs/ERD.md.

Designed for Python 3.9+ with zero mandatory third-party dependencies so the
pipeline runs out of the box, while keeping strict validation and clean
JSON serialization.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional


class SourceType(str, Enum):
    DATADOG = "datadog"
    PAGERDUTY = "pagerduty"
    SLACK = "slack"
    ZOOM = "zoom"
    GDOC = "gdoc"


class TrustTier(int, Enum):
    TELEMETRY = 1  # Datadog, PagerDuty (ground truth for timestamps & error rates)
    DOCS = 2       # Google Docs, runbooks, vendor notes
    CHATTER = 3    # Slack threads, Zoom transcripts


class MilestonePhase(str, Enum):
    FIRST_SYMPTOM = "first_symptom"
    OUTAGE_START = "outage_start"
    DETECTED = "detected"
    VENDOR_ACK = "vendor_ack"
    MITIGATED = "mitigated"
    RESOLVED = "resolved"


class ExclusionVerdict(str, Enum):
    APPLIES = "applies"
    RULED_OUT = "ruled_out"
    NEEDS_REVIEW = "needs_review"


class Audience(str, Enum):
    ENGINEERING = "engineering"
    EXECUTIVE = "executive"
    VENDOR_CLAIM = "vendor_claim"


def ensure_utc(dt: datetime, field_name: str = "timestamp") -> datetime:
    """Ensure a datetime is timezone-aware and normalized to UTC."""
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise ValueError(f"{field_name} must be timezone-aware (UTC), got naive datetime: {dt!r}")
    return dt.astimezone(timezone.utc)


def parse_utc(iso_str: str) -> datetime:
    """Parse an ISO-8601 timestamp string (supporting trailing 'Z') into UTC."""
    normalized = iso_str.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    return ensure_utc(dt, field_name="iso_str")


@dataclass(frozen=True)
class RawArtifact:
    artifact_id: str
    incident_id: str
    source_type: SourceType
    storage_uri: str
    sha256_hash: str
    ingested_at_utc: datetime
    source_metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "ingested_at_utc",
            ensure_utc(self.ingested_at_utc, "ingested_at_utc"),
        )


@dataclass(frozen=True)
class NormalizedEvent:
    """Single canonical event normalized from any of the 5 sources."""

    event_id: str
    artifact_id: str
    incident_id: str
    source_type: SourceType
    trust_tier: TrustTier
    timestamp_utc: datetime
    author: str
    content: str
    metrics_payload: Dict[str, Any] = field(default_factory=dict)
    permalink: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.event_id.strip():
            raise ValueError("event_id cannot be empty")
        object.__setattr__(
            self,
            "timestamp_utc",
            ensure_utc(self.timestamp_utc, "timestamp_utc"),
        )


@dataclass(frozen=True)
class CreditTier:
    """Credit awarded when achieved monthly uptime falls strictly below max_uptime_pct."""

    max_uptime_pct: float
    credit_pct: float

    def __post_init__(self) -> None:
        if not (0.0 < self.max_uptime_pct <= 100.0):
            raise ValueError(f"max_uptime_pct must be in (0, 100], got {self.max_uptime_pct}")
        if not (0.0 < self.credit_pct <= 100.0):
            raise ValueError(f"credit_pct must be in (0, 100], got {self.credit_pct}")


@dataclass(frozen=True)
class SLAContract:
    sla_contract_id: str
    vendor_name: str
    service_name: str
    monthly_uptime_target: float
    downtime_unit_minutes: int
    error_rate_threshold: float
    claim_window_days: int
    exclusions: List[str]
    credit_tiers: List[CreditTier]

    def __post_init__(self) -> None:
        if not (0.0 < self.monthly_uptime_target <= 100.0):
            raise ValueError("monthly_uptime_target must be in (0, 100]")
        if self.downtime_unit_minutes <= 0:
            raise ValueError("downtime_unit_minutes must be positive")
        if not (0.0 < self.error_rate_threshold <= 1.0):
            raise ValueError("error_rate_threshold must be a ratio in (0, 1]")
        if not self.credit_tiers:
            raise ValueError("credit_tiers cannot be empty")


@dataclass(frozen=True)
class TimelineMilestone:
    milestone_id: str
    phase: MilestonePhase
    timestamp_utc: datetime
    summary: str
    cited_event_ids: List[str]
    confidence: float = 1.0

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "timestamp_utc",
            ensure_utc(self.timestamp_utc, "timestamp_utc"),
        )
        if not (0.0 <= self.confidence <= 1.0):
            raise ValueError("confidence must be between 0.0 and 1.0")
        if not self.cited_event_ids:
            raise ValueError(f"Milestone {self.milestone_id} must include at least one citation")


@dataclass(frozen=True)
class ExclusionCheck:
    exclusion_clause: str
    verdict: ExclusionVerdict
    rationale: str
    cited_event_ids: List[str]
    confidence: float = 1.0

    def __post_init__(self) -> None:
        if not (0.0 <= self.confidence <= 1.0):
            raise ValueError("confidence must be between 0.0 and 1.0")
        if not self.cited_event_ids:
            raise ValueError(f"ExclusionCheck for '{self.exclusion_clause}' requires citations")


@dataclass(frozen=True)
class Discrepancy:
    topic: str
    description: str
    resolution_basis: str
    cited_event_ids: List[str]

    def __post_init__(self) -> None:
        if not self.cited_event_ids:
            raise ValueError(f"Discrepancy '{self.topic}' requires citations")


@dataclass(frozen=True)
class QualifyingInterval:
    """A single time bucket from telemetry that qualifies as contractual SLA downtime."""

    start_utc: datetime
    end_utc: datetime
    avg_error_rate: float
    cited_event_ids: List[str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "start_utc", ensure_utc(self.start_utc, "start_utc"))
        object.__setattr__(self, "end_utc", ensure_utc(self.end_utc, "end_utc"))
        if self.end_utc <= self.start_utc:
            raise ValueError("QualifyingInterval end_utc must be after start_utc")


@dataclass(frozen=True)
class SLAEvaluation:
    """Output of the deterministic SLA calculation engine."""

    incident_id: str
    sla_contract_id: str
    billing_month_minutes: int
    total_impact_minutes: int
    qualifying_downtime_minutes: int
    degraded_non_qualifying_minutes: int
    achieved_uptime_pct: float
    sla_breached: bool
    credit_pct_eligible: float
    claim_deadline_utc: datetime
    qualifying_intervals: List[QualifyingInterval] = field(default_factory=list)
    exclusions_blocking: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "claim_deadline_utc",
            ensure_utc(self.claim_deadline_utc, "claim_deadline_utc"),
        )


@dataclass(frozen=True)
class IncidentViewpoint:
    """Single canonical analysis IR rendered into Engineering, Executive, and Vendor views."""

    incident_id: str
    title: str
    vendor_name: str
    service_name: str
    region: str
    root_cause_summary: str
    root_cause_citations: List[str]
    ruled_out_hypotheses: List[str]
    business_impact_summary: str
    action_items: List[str]
    milestones: List[TimelineMilestone]
    exclusion_checks: List[ExclusionCheck]
    discrepancies: List[Discrepancy]
    sla_evaluation: SLAEvaluation
    requires_human_review: bool = False
    review_reasons: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
