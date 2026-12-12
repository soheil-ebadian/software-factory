# System Design: Cloud Incident & SLA Viewpoint Analyzer

## 1. End-to-End Architecture

```mermaid
flowchart TD
    subgraph Sources["Raw Input Sources (MVP: Files / V2: APIs & Webhooks)"]
        DD["Datadog Metrics & Monitors (Tier 1)"]
        PD["PagerDuty Incident Log (Tier 1)"]
        GD["Google Docs: Runbooks & Notes (Tier 2)"]
        SL["Slack War-Room Export (Tier 3)"]
        ZM["Zoom Transcript .vtt (Tier 3)"]
        SLA["Vendor SLA Contract (Structured JSON)"]
    end

    subgraph Pipeline["Python Analysis Pipeline"]
        ING["1. Ingestion & Parsers<br/>(Anchor Zoom UTC, Preserve Raw Artifacts)"]
        NORM["2. Unified Event Log<br/>(UTC Sorted + Trust Tiers + Citation IDs)"]
        DET["3A. Deterministic SLA Engine<br/>(5-min Buckets, Uptime %, Credit Tiers)"]
        LLM["3B. LLM Reasoning Engine<br/>(Timeline, Root Cause, Red Herrings, Exclusions)"]
        VER["4. Citation & Consistency Verifier<br/>(Reject Fabricated IDs, Flag Conflicts)"]
        CAN["5. Canonical IncidentViewpoint IR"]
    end

    subgraph Outputs["Multi-Audience Renderers"]
        ENG["Engineering Postmortem (.md)"]
        EXE["Executive Brief (.md)"]
        VEN["Vendor SLA Credit Claim (.md)"]
    end

    DD & PD & GD & SL & ZM --> ING
    ING --> NORM
    NORM --> DET
    SLA --> DET
    NORM --> LLM
    SLA --> LLM
    DET --> VER
    LLM --> VER
    VER --> CAN
    CAN --> ENG & EXE & VEN
```

---

## 2. Core Architectural Decisions (Interview Talking Points)

### Decision 1: Hybrid Deterministic + LLM Architecture
- **Problem:** Pure LLM pipelines hallucinate uptime math (`45 / 43200`), miscount 5-minute downtime buckets, and drift across runs. Pure deterministic pipelines cannot understand whether a Slack discussion ruled out a customer deploy.
- **Solution:** Split responsibilities cleanly:
  - **Deterministic Python (`sla_calculator.py`)** handles bucket aggregation, error-rate thresholding, monthly uptime %, credit tier lookup, and claim deadline calculation.
  - **LLM (`extractor.py`)** handles semantic synthesis: extracting milestones from messy conversation, separating root cause from red herrings, and evaluating qualitative SLA exclusions against evidence.

### Decision 2: Source-of-Truth Trust Hierarchy
- **Problem:** Humans in war rooms estimate times loosely and speculate wildly during outages.
- **Solution:** Tag every `NormalizedEvent` with a `trust_tier`:
  - `Tier 1 (Telemetry)`: Datadog & PagerDuty — authoritative for start/end times and error rates.
  - `Tier 2 (Docs)`: Google Docs / Runbooks / Vendor Postmortems — authoritative for architecture & confirmed findings.
  - `Tier 3 (Chatter)`: Slack & Zoom — valuable for decisions, human impact, and hypotheses, never overrides Tier 1 timestamps.
- When Tier 3 disagrees with Tier 1 (e.g., Zoom says "started at 14:15" vs. Datadog spike at `14:03`), the system records a structured `Discrepancy` object instead of silently picking one.

### Decision 3: Single Canonical IR -> Multi-Audience Renderers
- **Problem:** Prompting an LLM 3 separate times (once for Eng, Exec, Vendor) wastes tokens and creates dangerous inconsistencies (e.g., Exec doc says 52 min outage, Vendor claim says 45 min without explaining the difference).
- **Solution:** Produce one validated `IncidentViewpoint` intermediate representation (IR) that explicitly distinguishes:
  - **Total Customer-Impact Duration** (e.g., 52 min including degraded service)
  - **Contractual SLA Qualifying Downtime** (e.g., 45 min meeting the >=5% error threshold in 5-min buckets)
- Deterministic Jinja/Python renderers (or tightly constrained formatting passes) project that single IR into 3 tailored documents.

### Decision 4: Grounded Citations + Post-Generation Verification
- **Problem:** Cloud vendors routinely reject SLA claims lacking verifiable evidence; LLM hallucinations destroy trust.
- **Solution:** Every `NormalizedEvent` gets a stable `event_id` (e.g., `dd-004`, `slack-012`, `zoom-007`). The LLM must return structured JSON referencing those exact IDs. A deterministic **Verifier** step checks:
  1. Every cited `event_id` exists in the ingested event index.
  2. Every milestone and exclusion verdict has >= 1 citation.
  3. Any `needs_review` exclusion or unresolved conflict lowers confidence and surfaces a human-review warning banner in the output.

### Decision 5: Swappable LLM Adapter Pattern
- Define a small `LLMClient` protocol (`extract_incident_analysis(events, sla_contract) -> dict`).
- Ship with:
  - `MockLLMClient`: Rule-assisted/deterministic fixture adapter so the entire pipeline and test suite run offline with zero API keys.
  - `LiveLLMClient` (Gemini / OpenAI compatible): Uses structured JSON output schemas + strict retry on validation failure.

---

## 3. Scaling to Production (V2 Evolution)

| Concern | MVP (Local Python) | V2 (Production System) |
| :--- | :--- | :--- |
| **Triggering** | Manual CLI run on local folder | PagerDuty `incident.resolved` webhook enqueues an async job (Temporal / Celery / Cloud Tasks) |
| **Storage** | Local JSON files + in-memory models | PostgreSQL (structured ERD tables) + Object Storage (S3/GCS) for immutable raw artifacts |
| **Context Limits** | All events fit in 1 LLM context window | Chunked map-reduce or hybrid retrieval (BM25 + vector search over long Slack channels / 3-hour Zoom calls) |
| **PII / Secrets** | Synthetic clean data | Presidio / regex redaction layer before sending Slack/Zoom text to external LLM APIs |
| **Human Review** | CLI review of generated Markdown | Web UI showing side-by-side citations + "Approve & Submit Vendor Claim" button |
| **Observability** | Local unit & eval tests | Prompt versioning, LangSmith/OpenTelemetry traces, golden-incident regression evals in CI |


---

## 4. Target Full-Platform System Design (Phases 1–6: Hive DB + Service + LiteLLM + MCP + K8s + ArgoCD)

```mermaid
flowchart TB
    subgraph Entry["1. Interfaces, Triggers & Agent Clients"]
        UI["Web UI Dashboard<br/>(Phase 2)"]
        TRG["Event Triggers<br/>(PagerDuty Webhook / Slack / Cron)<br/>(Phase 2)"]
        AGENT["AI IDE / Agent Host<br/>(Phase 4)"]
    end

    subgraph K8S["2. Kubernetes Cluster — namespace: sla-platform (Phase 5)"]
        SVC["SLA Analyzer Service<br/>(FastAPI + Deterministic SLA Math<br/>+ Citation Verifier + 3 Renderers)<br/>Pod :8000"]
        MCP["MCP Server<br/>(list_incidents, query_events,<br/>run_sla_analysis, get_viewpoint)<br/>Pod :8080"]
        LITE["LiteLLM Governance Proxy<br/>(Virtual Keys, Spend Caps, Rate Limits,<br/>Fallback Routing, Audit Logs)<br/>Pod :4000"]
    end

    subgraph LLMS["3. Upstream LLM Providers"]
        PROV["Gemini / OpenAI / Anthropic / Mock"]
    end

    subgraph DATA["4. Data Plane — Hive-Style Analytical DB (Phase 1)"]
        HIVE["Hive-Partitioned Lakehouse & SQL Engine<br/>year=YYYY/month=MM/source=...<br/>Tables: incidents, raw_artifacts, normalized_events,<br/>sla_contracts, sla_evaluations, viewpoint_reports"]
    end

    subgraph GITOPS["5. GitOps & CI/CD Control Plane (Phase 6)"]
        GH["GitHub Repo + Actions CI<br/>(25 Unit Tests + Golden AI Evals)"]
        REG["Container Registry<br/>(GHCR / Docker Hub)"]
        ARGO["ArgoCD Controller<br/>(Watches k8s/ overlays & Auto-Syncs)"]
    end

    UI -->|"HTTP REST"| SVC
    TRG -->|"POST /triggers/webhook"| SVC
    AGENT -->|"MCP Tool Calls"| MCP
    MCP -->|"REST / Repo"| SVC
    MCP -->|"SQL Read"| HIVE
    SVC -->|"SQL Read & Write"| HIVE
    SVC -->|"OpenAI-compatible /v1"| LITE
    LITE -->|"Governed LLM Calls"| PROV

    GH -->|"Build & Push Image"| REG
    GH -->|"Desired k8s State"| ARGO
    REG -.->|"Pull Image"| K8S
    ARGO -->|"Sync & Self-Heal"| K8S
```
