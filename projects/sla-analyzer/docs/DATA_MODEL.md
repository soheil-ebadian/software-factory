# Data Model & Database Schema (Entity-Relationship Diagram)

This document defines the relational schema for persisting incidents, raw evidence, normalized events, structured SLA contracts, deterministic calculations, and citation-backed viewpoints. Our Python `dataclasses` in `src/sla_analyzer/models.py` mirror these entities 1:1.

## 1. Relational Schema Diagram

```mermaid
erDiagram
    INCIDENT ||--o{ RAW_ARTIFACT : "has"
    RAW_ARTIFACT ||--o{ NORMALIZED_EVENT : "parsed_into"
    SLA_CONTRACT ||--o{ SLA_CREDIT_TIER : "defines"
    SLA_CONTRACT ||--o{ INCIDENT : "governs"

    INCIDENT ||--o{ TIMELINE_MILESTONE : "reconstructs"
    INCIDENT ||--o{ EXCLUSION_CHECK : "evaluates"
    INCIDENT ||--o{ DISCREPANCY : "flags"
    INCIDENT ||--|| SLA_EVALUATION : "produces"
    INCIDENT ||--o{ VIEWPOINT_REPORT : "renders"

    TIMELINE_MILESTONE ||--o{ EVIDENCE_CITATION : "supported_by"
    EXCLUSION_CHECK ||--o{ EVIDENCE_CITATION : "supported_by"
    DISCREPANCY ||--o{ EVIDENCE_CITATION : "evidenced_by"
    NORMALIZED_EVENT ||--o{ EVIDENCE_CITATION : "referenced_in"

    INCIDENT {
        string incident_id PK
        string title
        string service_name
        string region
        string sla_contract_id FK
        datetime started_at_utc
        datetime resolved_at_utc
        string status
    }

    RAW_ARTIFACT {
        string artifact_id PK
        string incident_id FK
        string source_type "datadog|pagerduty|slack|zoom|gdoc"
        string storage_uri
        string sha256_hash
        datetime ingested_at_utc
        json source_metadata "e.g. zoom_meeting_start_utc"
    }

    NORMALIZED_EVENT {
        string event_id PK "Stable citation key e.g. dd-001"
        string artifact_id FK
        string incident_id FK
        string source_type
        int trust_tier "1=Telemetry, 2=Docs, 3=Chatter"
        datetime timestamp_utc
        string author
        text content
        json metrics_payload "e.g. error_rate, latency_p99"
        string permalink
    }

    SLA_CONTRACT {
        string sla_contract_id PK
        string vendor_name
        string service_name
        float monthly_uptime_target "e.g. 99.95"
        int downtime_unit_minutes "e.g. 5"
        float error_rate_threshold "e.g. 0.05"
        int claim_window_days "e.g. 30"
        json exclusions_list
    }

    SLA_CREDIT_TIER {
        string tier_id PK
        string sla_contract_id FK
        float max_uptime_pct "Applies when uptime < max_uptime_pct"
        float credit_pct "e.g. 10.0, 25.0, 100.0"
    }

    TIMELINE_MILESTONE {
        string milestone_id PK
        string incident_id FK
        string phase "first_symptom|outage_start|detected|vendor_ack|mitigated|resolved"
        datetime timestamp_utc
        text summary
        float confidence
    }

    EXCLUSION_CHECK {
        string check_id PK
        string incident_id FK
        string exclusion_clause
        string verdict "applies|ruled_out|needs_review"
        text rationale
        float confidence
    }

    DISCREPANCY {
        string discrepancy_id PK
        string incident_id FK
        string topic "timestamp|root_cause|scope"
        text description
        string resolution_basis "e.g. Tier 1 telemetry overrides Tier 3 chatter"
    }

    EVIDENCE_CITATION {
        string citation_id PK
        string event_id FK
        string target_type "milestone|exclusion_check|discrepancy"
        string target_id
        text excerpt
    }

    SLA_EVALUATION {
        string evaluation_id PK
        string incident_id FK
        int billing_month_minutes "e.g. 43200"
        int total_impact_minutes "Includes degraded periods"
        int qualifying_downtime_minutes "Strictly per SLA definition"
        float achieved_uptime_pct
        boolean sla_breached
        float credit_pct_eligible
        datetime claim_deadline_utc
        boolean exclusions_blocking
    }

    VIEWPOINT_REPORT {
        string report_id PK
        string incident_id FK
        string audience "engineering|executive|vendor_claim"
        text markdown_body
        datetime generated_at_utc
        boolean requires_human_review
    }
```

---

## 2. Why This Data Model Works in Production

1. **Immutable Provenance (`RAW_ARTIFACT` + `sha256_hash`):** Raw exports are never mutated. Pipeline improvements can be replayed deterministically from the exact original artifacts.
2. **First-Class Citations (`EVIDENCE_CITATION`):** Modeling citations as an explicit join entity enforces referential integrity—making hallucinated citations structurally impossible.
3. **Separation of Math vs. Prose (`SLA_EVALUATION` vs. `VIEWPOINT_REPORT`):** Deterministic numbers live in `SLA_EVALUATION`. All three `VIEWPOINT_REPORT` rows read from the same calculation, preventing drift across leadership decks and vendor dispute letters.
4. **Meeting-Anchor Metadata (`RAW_ARTIFACT.source_metadata`):** Zoom `.vtt` transcripts only contain relative offsets (`00:14:22.000`). Storing `meeting_start_utc` on `RAW_ARTIFACT` enables reproducible conversion to absolute UTC.
