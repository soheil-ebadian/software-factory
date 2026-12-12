# AI System Design Interview Walkthrough & Study Guide

Use this cheat sheet to present the **Cloud Incident & Vendor SLA Viewpoint Analyzer** in a 5-minute system design pitch and handle senior/staff-level follow-up questions.

---

## 1. The 5-Minute Whiteboard Pitch

1. **Clarify the Hard Problem (30s):**
   *"This isn't a generic summarization problem. We're fusing noisy human chatter (Slack, Zoom) with hard telemetry (Datadog, PagerDuty) and legal rules (cloud vendor SLA) to produce outputs where a wrong timestamp or hallucinated quote gets a credit claim rejected."*
2. **Data Model & Trust Hierarchy (60s):**
   - Store immutable raw artifacts with `SHA-256` hashes + source metadata (like Zoom's `meeting_start_utc` anchor).
   - Normalize all 5 sources into one UTC-sorted `NormalizedEvent` stream tagged with **Trust Tiers**: `Tier 1 Telemetry > Tier 2 Docs > Tier 3 Chatter`, and stable `event_id` citation keys.
3. **Hybrid Two-Brain Architecture (90s):**
   - **Deterministic Python (`sla_engine.py`)** owns all math: 5-minute error-rate buckets, separating *qualifying SLA downtime* (45m) from *degraded customer impact* (10m), exact calendar-month minutes, uptime %, credit tier lookup, and 30-day filing deadline.
   - **LLM (`extractor.py`)** owns semantic reasoning: timeline synthesis, ruling out early Slack red herrings by reading the *full* chronological thread, flagging contradictions, and evaluating qualitative SLA exclusions (`customer_misconfiguration`, `scheduled_maintenance`).
4. **Guardrails & Verification Gate (60s):**
   - Enforce grounded citations in both schema (`__post_init__`) and a deterministic **Citation Verifier**.
   - If the LLM fabricates an `event_id`, feed the exact error back in a **self-correcting retry loop**.
   - Automatically escalate `requires_human_review` when confidence `< 0.80`, sources are missing, or exclusions block credits.
5. **Single Canonical IR → 3 Renderers + Evals (60s):**
   - Render Engineering, Executive, and Vendor Claim viewpoints from ONE validated `IncidentViewpoint` so metrics never diverge across audiences.
   - Back the whole system with a golden eval harness (`evals/run_evals.py`) measuring math accuracy, citation grounding, exclusion accuracy, conflict recall, and adversarial hallucination rejection.

---

## 2. Top 8 Interview Follow-Up Questions & Strong Answers

### Q1: What if an outage lasts 6 hours with 5,000 Slack messages and a 4-hour Zoom transcript that exceed the context window?
- **Answer:** Switch Stage 3B from single-pass extraction to a **hierarchical Map-Reduce + Retrieval** pattern:
  1. **Filter/Pre-compress:** Deduplicate bot noise and keep Tier 1 Datadog buckets summarized deterministically outside the LLM.
  2. **Map:** Chunk Slack/Zoom into 15-minute windows and extract candidate milestones, hypotheses, and vendor quotes (preserving exact `event_id`s).
  3. **Reduce:** Synthesize the compressed candidate facts + Tier 2 Docs into the canonical `IncidentViewpoint`, then run targeted BM25/vector retrieval over raw events for any `NEEDS_REVIEW` SLA exclusion clauses.

### Q2: How do you prevent sensitive customer PII or API tokens from Slack/Zoom from leaking to an external LLM?
- **Answer:** Insert a **deterministic redaction middleware** between Normalization and Prompt Building (e.g., Microsoft Presidio + custom regex patterns for JWTs, AWS keys, emails, customer IDs). Replace sensitive values with reversible placeholders (`<CUSTOMER_EMAIL_1>`) inside the LLM payload, while keeping the raw artifact encrypted at rest in internal storage.

### Q3: Why didn't you use a Vector Database / RAG for everything?
- **Answer:** Standard top-K vector similarity search **breaks chronological reasoning**! During incidents, an early Slack hypothesis (*"did our deploy break DB?"*) and its disproof 6 minutes later (*"no, it was just CSS"*) might not both appear in top-K, causing false exclusions. For a single incident, chronological windowing + Trust Tiers beats naive RAG; vector search only belongs as a secondary helper for huge multi-day outages or searching historical incidents.

### Q4: How do you handle parsing real-world Cloud Vendor SLA PDFs that change over time?
- **Answer:** Treat SLA contract ingestion as an **offline, human-approved workflow**, not a per-incident LLM call. Run an LLM extraction job once when a vendor updates their SLA PDF to generate a versioned `sla_contract.json` (`sla-aws-rds-2026-v2`), have Legal/FinOps sign off on the diff, and link each `INCIDENT` to the exact contract version active on that date.

### Q5: What if two separate outages happen in the same billing month?
- **Answer:** Because we separate `SLA_EVALUATION` and `QualifyingInterval` per incident, a **Monthly SLA Rollup** job simply unions all deduplicated `QualifyingInterval`s for `(vendor, service, region, year-month)` across incidents in that calendar month and re-runs the exact same deterministic uptime formula and credit tier lookup.

### Q6: How do you evaluate and prevent regressions when you upgrade the LLM or tweak prompts?
- **Answer:** Run `evals/run_evals.py` in CI against a curated **Golden Incident Dataset** (including edge cases: deploy red herring, ambiguous root cause, partial sources, non-breach outage, exclusion-applies outage). Gate merges on:
  - `100%` deterministic SLA math
  - `100%` citation grounding (zero unverified IDs)
  - `>= 95%` conflict detection recall & exclusion verdict agreement.

### Q7: Why use `temperature = 0.0` and still keep a deterministic verifier?
- **Answer:** `temperature = 0.0` reduces variance, not hallucinations. Even at temperature 0, LLMs can misread an ID (`slack-004` → `slack-040`) or skip a required exclusion clause. Deterministic post-validation + retry makes correctness an enforced system invariant instead of a statistical hope.

### Q8: How would you deploy this in production (V2)?
- **Answer:** Trigger asynchronously via a **PagerDuty `incident.resolved` webhook** into a durable workflow engine (**Temporal** or Cloud Workflows):
  - Activity 1: Pull Datadog, PagerDuty, Slack channel, Zoom Cloud recording VTT, and Google Doc via OAuth APIs; persist raw blobs to S3/GCS + metadata in Postgres.
  - Activity 2: Run deterministic SLA math + LLM extraction + verifier (with automatic retries and dead-letter alerting).
  - Activity 3: Post draft links into the incident Slack channel and route to a lightweight review UI where the Incident Commander clicks **Approve** before exporting the formal Vendor SLA Credit Claim.
