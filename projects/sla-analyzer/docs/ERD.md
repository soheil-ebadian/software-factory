# Engineering Requirements Document (ERD): Cloud Incident & SLA Viewpoint Analyzer

- **Related Docs:** `PRD.md` | `SYSTEM_DESIGN.md` | `DATA_MODEL.md`
- **Target Runtime (MVP):** Python 3.9+ (zero mandatory external dependencies in core; optional LLM SDKs for live mode)
- **Owner / Goal:** Translates PRD product goals into concrete technical specifications, interfaces, algorithms, failure modes, and verification criteria.

---

## 1. Technical Objectives & Architectural Constraints

1. **Strict Separation of Concerns:** Separate deterministic engineering logic (parsing, UTC alignment, SLA math, citation validation) from probabilistic LLM reasoning (narrative extraction, red-herring filtering, qualitative SLA exclusion analysis).
2. **Reproducibility & Idempotency:** Given identical raw artifacts, SLA contract, and model config, the pipeline must produce stable `event_id`s, identical SLA math, and auditable provenance hashes (`sha256`).
3. **Fail-Fast Contracts:** Invalid timestamps (naive datetimes), malformed SLA contracts, or uncited AI claims must fail validation immediately rather than silently leaking into executive or vendor reports.
4. **Adapter Isolation:** LLM provider code must sit behind a narrow `LLMClient` interface so offline development, unit testing, and CI evaluations run without API keys or network calls.

---

## 2. System Module Boundaries & Contracts

```text
sla_analyzer/src/sla_analyzer/
├── models.py          # Immutable domain models + schema invariants (UTC, citations)
├── ingestion.py       # Source-specific parsers (Datadog, PagerDuty, Slack, Zoom VTT, GDoc)
├── sla_engine.py      # Structured SLA loader + deterministic downtime/uptime/credit math
├── llm_client.py      # LLMClient Protocol + MockLLMClient + LiveLLMClient (Gemini/OpenAI)
├── extractor.py       # Prompt builder + structured extraction + Citation Verifier
├── renderer.py        # Projects canonical IncidentViewpoint -> Eng / Exec / Vendor Markdown
└── cli.py             # End-to-end runnable CLI orchestrator
```

### 2.1 Input Artifact Specifications (MVP)

| Source | Format | Trust Tier | Timestamp Format | Required Fields / Notes |
| :--- | :--- | :--- | :--- | :--- |
| **Datadog** | JSON (`datadog.json`) | `1 (TELEMETRY)` | ISO-8601 UTC per bucket + monitor events | `buckets[]` (`start_utc`, `end_utc`, `error_rate`, `p99_ms`, `request_count`), `monitor_events[]` |
| **PagerDuty** | JSON (`pagerduty.json`) | `1 (TELEMETRY)` | ISO-8601 UTC | `incident_id`, `timeline[]` (`type`: trigger/ack/escalate/resolve, `at`, `actor`, `summary`) |
| **Google Docs** | Markdown/Text (`incident_notes.md`) | `2 (DOCS)` | ISO-8601 UTC section headers or metadata header | Investigation notes, vendor ticket findings, architecture context |
| **Slack** | JSON (`slack.json`) | `3 (CHATTER)` | Unix epoch string (`ts`, e.g. `"1765202880.000100"`) | `channel`, `messages[]` (`ts`, `user`, `text`, `thread_ts`, `permalink`) |
| **Zoom** | WebVTT (`zoom_transcript.vtt`) + sidecar metadata | `3 (CHATTER)` | Relative cues (`HH:MM:SS.mmm --> HH:MM:SS.mmm`) | **Must** receive `meeting_start_utc` anchor in manifest/metadata to compute absolute UTC |
| **Vendor SLA** | JSON (`sla_contract.json`) | Config | N/A | Conforms to `SLAContract` schema (target %, unit mins, error threshold, credit tiers, exclusions, claim window) |

---

## 3. Detailed Functional Engineering Requirements

### ER-1: Ingestion, Hashing & Stable Citation IDs
- Every ingested file MUST be hashed (`SHA-256`) and recorded as a `RawArtifact`.
- Every parsed record MUST receive a deterministic, human-readable `event_id` prefixed by source:
  - Datadog: `dd-001`, `dd-002`, ...
  - PagerDuty: `pd-001`, ...
  - Google Doc: `gdoc-001`, ...
  - Slack: `slack-001`, ...
  - Zoom: `zoom-001`, ...
- **Zoom Anchor Requirement:** If `meeting_start_utc` is missing for a `.vtt` file, the ingestion layer MUST raise a `ValueError` rather than guessing the meeting date.
- The final `NormalizedEvent` stream MUST be sorted ascending by `(timestamp_utc, trust_tier, event_id)`.

### ER-2: Deterministic SLA Calculation Engine (`sla_engine.py`)
The LLM MUST NEVER calculate uptime or credits. Exact rules:
1. **Billing Month Length:** Compute exact minutes in the incident's UTC calendar month using `calendar.monthrange(year, month)[1] * 24 * 60` (e.g., 30 days = `43,200` min; 31 days = `44,640` min; Feb = `40,320` / `41,760` min).
2. **Qualifying Downtime Interval:**
   - Filter Datadog metric buckets (Tier 1) where `bucket_duration == contract.downtime_unit_minutes` (or aggregate 1-min points into `downtime_unit_minutes` windows).
   - A bucket **qualifies as contractual SLA downtime** iff `avg_error_rate >= contract.error_rate_threshold` (e.g., `>= 0.05`).
   - A bucket counts as **degraded (non-qualifying) customer impact** iff `0.01 <= avg_error_rate < contract.error_rate_threshold`.
   - `total_impact_minutes = qualifying_downtime_minutes + degraded_non_qualifying_minutes`.
3. **Monthly Uptime Formula:**
   `achieved_uptime_pct = (1 − qualifying_downtime_minutes / billing_month_minutes) × 100`
   Rounded to 4 decimal places for display; comparisons performed on unrounded `float` (or `Decimal` for financial billing in V2).
4. **Credit Tier Lookup:**
   - Sort `contract.credit_tiers` ascending by `max_uptime_pct` (strictest tier first, e.g., `<95.0% -> 100%`, `<99.0% -> 25%`, `<99.95% -> 10%`).
   - Select the **highest** `credit_pct` whose `max_uptime_pct > achieved_uptime_pct`. If none match, `credit_pct_eligible = 0.0` and `sla_breached = False`.
5. **Claim Deadline:**
   - `claim_deadline_utc = incident_end_utc + timedelta(days=contract.claim_window_days)` (or end-of-month + claim window depending on vendor clause; configurable per contract).

### ER-3: LLM Extraction & Grounding Contract (`extractor.py`)
- **Input Packing:** Pass the chronologically sorted `NormalizedEvent` log formatted with explicit citation tags (`[dd-004 | Tier 1 | 14:03:00Z] ...`) plus the structured `SLAContract.exclusions`.
- **Structured JSON Output:** The LLM MUST return strict JSON containing:
  - `root_cause_summary` + `root_cause_citations[]`
  - `ruled_out_hypotheses[]`
  - `business_impact_summary`
  - `action_items[]`
  - `milestones[]` (`phase`, `timestamp_utc`, `summary`, `cited_event_ids[]`, `confidence`)
  - `exclusion_checks[]` (`exclusion_clause`, `verdict`, `rationale`, `cited_event_ids[]`, `confidence`)
  - `discrepancies[]` (`topic`, `description`, `resolution_basis`, `cited_event_ids[]`)
- **Low-Temperature Extraction:** Live LLM calls MUST use `temperature=0.0` (or lowest supported value) and schema-constrained JSON output.

### ER-4: Post-Extraction Verification Gate (Guardrail Layer)
Before constructing `IncidentViewpoint`, a deterministic **Verifier** MUST validate the LLM response:
1. **Citation Existence Check:** Every `event_id` in any `cited_event_ids` list MUST exist in the ingested event index. Unknown/hallucinated IDs MUST raise a `CitationVerificationError` (triggering retry in live mode or failing loudly).
2. **Completeness Check:** Every clause listed in `contract.exclusions` MUST appear in `exclusion_checks`.
3. **Human-in-the-Loop Escalation Flags:** Automatically set `requires_human_review = True` and populate `review_reasons` if ANY of the following hold:
   - Any `ExclusionCheck` has verdict `NEEDS_REVIEW` or `APPLIES`.
   - Any `TimelineMilestone` or `ExclusionCheck` has `confidence < 0.80`.
   - Any `Discrepancy` involves a timestamp difference exceeding 5 minutes between Tier 1 and Tier 3 sources (surfaced as an audit note).

### ER-5: Multi-Audience Viewpoint Renderer (`renderer.py`)
- Must render **3 distinct Markdown documents** purely from the single validated `IncidentViewpoint` + event lookup table (zero additional LLM calls needed for MVP, guaranteeing 100% numeric fidelity):
  1. `engineering_postmortem.md`
  2. `executive_brief.md`
  3. `vendor_sla_claim.md`
- Every inline citation `[event_id]` MUST be accompanied by an **Evidence Appendix** table mapping each cited `event_id` to its source, UTC timestamp, author, and excerpt/permalink.

---

## 4. Non-Functional Engineering Requirements

| Category | MVP Requirement | V2 Production Requirement |
| :--- | :--- | :--- |
| **Latency** | `< 1s` with `MockLLMClient`; `< 15s` with Live LLM | `< 60s` end-to-end async job post-incident resolution |
| **Determinism** | 100% deterministic math + 100% reproducible mock runs | Version-pinned prompts, model IDs, and raw artifact snapshots |
| **Context Scaling** | Single-pass prompt (up to ~100k tokens) | Map-reduce summarization per source + hybrid retrieval for multi-hour outages |
| **Security & PII** | Synthetic data only; API keys read strictly from env vars (`GEMINI_API_KEY` / `OPENAI_API_KEY`) | Pre-LLM PII/secret scrubbing (tokens, emails, customer IDs), encrypted storage, RBAC |
| **Cost Control** | Zero cost in mock/test mode | Token budgeting + prompt caching for repeated SLA contract & event prefixes |
| **Observability** | Structured console summary + verification report | OpenTelemetry traces, prompt/response audit logs, token cost per incident |

---

## 5. Failure Modes & Mitigations

| Failure Mode | Impact | Engineering Mitigation |
| :--- | :--- | :--- |
| **Zoom transcript lacks UTC anchor** | All Zoom quotes shifted to wrong date/time | Require `meeting_start_utc` in incident manifest; hard fail on missing anchor |
| **LLM hallucinates `event_id` (e.g. `slack-999`)** | Vendor rejects SLA claim due to fake evidence | Deterministic Citation Verifier checks set membership; retries once with error feedback, else fails |
| **LLM miscalculates uptime %** | Wrong credit tier claimed | LLM never computes math; `sla_engine.py` owns all arithmetic |
| **Slack red herring mistaken for root cause** | False `customer_misconfiguration` exclusion blocks valid credit | Prompt explicitly requires checking *later* chronological events + Tier 2 Docs before concluding exclusions |
| **Partial/corrupted input file (e.g. missing Zoom file)** | Pipeline crashes unnecessarily | Support partial-source ingestion with explicit warning in `review_reasons` (only Datadog telemetry is strictly required for SLA math) |
| **Live LLM rate limit or malformed JSON** | Unreliable automation | Exponential backoff retry + JSON schema validation + graceful fallback error reporting |

---

## 6. Verification & Evaluation Plan

1. **Unit Tests (`tests/`):**
   - `test_models.py`: UTC enforcement, citation invariants, contract validation.
   - `test_ingestion.py`: Datadog/PagerDuty/Slack/Zoom `.vtt`/GDoc parsing, Zoom offset-to-UTC math, SHA-256 hashing, deterministic sort order.
   - `test_sla_engine.py`: Exact downtime bucket counting, degraded vs. qualifying separation, 28/30/31-day months, boundary uptime % credit tiers, non-breach scenario.
   - `test_extractor_verifier.py`: Rejects hallucinated `event_id`s, flags missing exclusion checks, triggers `requires_human_review` on low confidence.
2. **Golden Scenario Evaluation (`evals/`):**
   - Run the full end-to-end pipeline on the synthetic Managed Postgres outage and assert:
     - Qualifying downtime = `45` min; total impact = `52` min (or exact synthetic bucket totals).
     - Timestamp conflict (`14:03` Datadog vs. `14:15` Zoom) detected and resolved via Tier 1 precedence.
     - Deploy red herring (`13:55` deploy) ruled out with citations to both the Slack suspicion and the later Zoom/GDoc disproof.
     - 100% of cited `event_id`s resolve to real events across all 3 rendered reports.
