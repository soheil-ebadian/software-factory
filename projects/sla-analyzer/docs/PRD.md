# Product Requirements Document (PRD): Cloud Incident & SLA Viewpoint Analyzer

## 1. Problem Statement
When a major cloud vendor outage hits production, incident evidence fragments across at least five tools:
- **Datadog** (exact error-rate curves, latency spikes, monitor state transitions)
- **PagerDuty** (page trigger, acknowledgement, escalation, resolution times)
- **Slack** (noisy war-room troubleshooting, hypotheses, workarounds, vendor ticket links)
- **Zoom** (spoken bridge call transcripts with relative timestamps and verbal approximations)
- **Google Docs** (architecture runbooks, postmortem notes, and the vendor's SLA contract PDF/Doc)

After recovery, teams spend hours manually stitching this together—often producing contradictory timelines across engineering and leadership, or missing the vendor's strict **30-day SLA credit claim window** because nobody calculated qualifying downtime intervals against SLA exclusions.

## 2. Product Goal
Build a hybrid AI + deterministic analysis system that ingests multi-source incident artifacts and a vendor SLA contract, reconciles conflicting evidence using a source-of-truth hierarchy, calculates exact contractual SLA compliance, and outputs **three audience-tailored, citation-backed viewpoints** from a single canonical analysis.

---

## 3. Target Personas & Output Viewpoints

| Audience | Primary Goal | What Their Viewpoint Must Answer |
| :--- | :--- | :--- |
| **Engineering / SRE** | Learn & prevent recurrence | Exact UTC timeline, MTTD/MTTR, root cause vs. ruled-out red herrings, telemetry gaps, concrete action items. |
| **Executive / Leadership** | Assess business impact & vendor risk | Customer-facing duration (including degraded periods), business impact summary, SLA breach verdict, credit recovery amount, vendor responsiveness. |
| **Cloud Vendor Claim** | Win SLA service credit dispute | Qualifying outage intervals meeting the contract's error-rate & duration definitions, hard Datadog proof, explicit rebuttals of SLA exclusions (e.g., proving it was *not* customer misconfiguration), credit tier math, and filing deadline. |

---

## 4. Scope: MVP vs. V2

### In Scope (MVP — Runnable Local Python Prototype)
- File-based ingestion for 5 synthetic/exported sources: Datadog JSON, PagerDuty JSON, Slack JSON export, Zoom `.vtt` transcript, Google Doc `.md`/`.txt`.
- Normalization into a unified UTC event log with explicit **Trust Tiers** (Telemetry > Docs > Human Chatter).
- Structured SLA Contract schema (monthly uptime target, downtime unit/threshold, exclusions, credit tiers, claim window).
- Hybrid analysis engine:
  - **Deterministic Python** for qualifying downtime intervals, monthly uptime %, breach status, credit tier, and claim deadline.
  - **LLM-powered (with swappable Mock/Live adapter)** for timeline milestone extraction, conflict detection, red-herring filtering, and SLA exclusion analysis.
- Citation verifier ensuring every claim references valid normalized `event_id`s.
- Generation of all 3 Markdown viewpoints from one canonical `IncidentViewpoint` object.
- Automated evaluation/test suite verifying math accuracy, citation grounding, and conflict resolution.

### Out of Scope for MVP (V2 Production Roadmap)
- Live OAuth/webhook connectors (Slack Events API, Zoom Cloud Webhooks, Datadog API, Google Drive API).
- Persistent PostgreSQL database & web UI with human-in-the-loop approval workflow.
- Automated PDF-to-JSON SLA contract ingestion with legal sign-off.
- Multi-incident monthly rollup across multiple cloud regions/services.

---

## 5. Functional Requirements
- **FR-1 (Multi-Source Ingestion):** Parse raw exports from Datadog, PagerDuty, Slack, Zoom `.vtt`, and Google Docs without mutating raw artifacts.
- **FR-2 (UTC Alignment & Normalization):** Convert all timestamps—including Zoom's relative `HH:MM:SS` offsets—into timezone-aware UTC `datetime` values.
- **FR-3 (Trust-Tier Conflict Resolution):** When sources disagree (e.g., verbal Zoom estimate vs. Datadog monitor timestamp), prioritize Tier 1 telemetry for outage boundaries and explicitly record the discrepancy.
- **FR-4 (Deterministic SLA Calculation):** Compute qualifying SLA downtime strictly using contractual rules (e.g., consecutive 5-minute buckets with error rate >= 5%), separate from total degraded customer-impact time.
- **FR-5 (Exclusion Assessment):** Evaluate each contractual exclusion (e.g., customer deploy/misconfiguration, scheduled maintenance) against incident evidence and output a verdict (`applies`, `ruled_out`, `needs_review`) with citations.
- **FR-6 (Citation Grounding):** Every extracted milestone, root cause claim, and exclusion rebuttal must carry at least one valid `event_id` citation. Uncited or fabricated citations must be flagged or rejected.
- **FR-7 (Multi-Viewpoint Rendering):** Generate Engineering, Executive, and Vendor Claim reports from the same canonical structured object so metrics never diverge.

---

## 6. Non-Functional Requirements & AI Evals
- **Zero-Hallucination Math:** 100% of uptime percentages, downtime minutes, credit percentages, and claim deadlines must be computed deterministically in code, never by an LLM.
- **Auditability:** Every output report can be traced back through `event_id` -> `raw_artifact` -> original line/timestamp.
- **Determinism & Testability:** System runs offline with a deterministic `MockLLMClient` for CI/unit tests and swaps cleanly to a real LLM API (`Gemini`, `OpenAI`, etc.) via an interface.
- **Evaluation Targets:**
  - SLA math accuracy: **100%**
  - Citation validity rate (every cited `event_id` exists in the normalized log): **100%**
  - Conflict detection recall (catches engineered timestamp/root-cause conflicts): **>= 95%**
  - Exclusion classification accuracy (correctly rules out the Slack deploy red herring): **100%** on benchmark scenarios.
