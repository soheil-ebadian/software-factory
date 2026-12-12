# Code Architecture, Module Interaction & Production Playbook

This guide explains how every file, Python module, test, and eval in `sla_analyzer` fits together, how to step through and debug the code line-by-line, how to practice editing it, and how to push it to GitHub and land it in production.

---

## 1. Repository Layout (GitHub-Ready Structure)

```text
sla_analyzer/
├── .github/workflows/ci.yml   # GitHub Actions: runs unit tests + evals + CLI smoke tests on every push/PR
├── .vscode/launch.json        # One-click IDE debugger configs (breakpoints in any module)
├── Dockerfile                 # Non-root Python 3.12 production container image
├── Makefile                   # One-word dev commands: make test, make eval, make run, make run-all
├── pyproject.toml             # Standard Python package config + 'sla-analyzer' CLI entrypoint
├── .gitignore                 # Keeps output/, __pycache__/, .env out of Git
├── .env.example               # Template for GEMINI_API_KEY / OPENAI_API_KEY
├── README.md                  # Repo front page & quickstart
│
├── docs/                      # Living engineering & product specs
│   ├── PRD.md                 # Product Requirements (synced to Google Docs)
│   ├── ERD.md                 # Engineering Requirements (synced to Google Docs)
│   ├── SYSTEM_DESIGN.md       # High-level architecture & design trade-offs
│   ├── DATA_MODEL.md          # Relational Entity-Relationship Diagram
│   ├── CODE_ARCHITECTURE_GUIDE.md  # <-- You are here
│   └── INTERVIEW_GUIDE.md     # 5-min pitch + 8 senior/staff follow-up Q&As
│
├── src/sla_analyzer/          # Core application package (layered, zero circular imports)
│   ├── models.py              # Layer 0: Immutable dataclasses, enums, UTC/citation invariants
│   ├── ingestion.py           # Layer 1: Raw file SHA-256 hashing + 5 source parsers -> UTC events
│   ├── sla_engine.py          # Layer 2A: Structured SLA loader + deterministic uptime/credit math
│   ├── llm_client.py          # Layer 2B: Prompt builder + LLMClient protocol (Mock, Gemini, OpenAI)
│   ├── extractor.py           # Layer 3: LLM orchestration + Citation Verifier + retry loop + review flags
│   ├── renderer.py            # Layer 4: Single canonical IR -> Engineering / Executive / Vendor Markdown
│   └── cli.py                 # Layer 5: End-to-end entrypoint tying Layers 1-4 together
│
├── sample_data/               # Versioned synthetic benchmark incidents
│   ├── inc_2026_1208/                     # Scenario 1: Vendor breach -> 10% credit eligible
│   ├── inc_2026_1215_customer_exclusion/  # Scenario 2: Customer misconfig -> credit blocked (0%)
│   └── inc_2026_1222_short_non_breach/    # Scenario 3: Short outage within SLA -> 0% + partial source
│
├── tests/                     # Fast offline unit & integration tests (25 tests, <50ms)
│   ├── test_models.py
│   ├── test_ingestion.py
│   ├── test_sla_engine.py
│   ├── test_extractor.py
│   ├── test_renderer_cli.py
│   └── test_live_adapters.py
│
└── evals/
    └── run_evals.py           # Golden AI evaluation scorecard (works with mock, gemini, or openai)
```

---

## 2. How Modules Depend on Each Other (Import Graph)

Notice this is a strict **Directed Acyclic Graph (DAG)**—there are zero circular imports. `models.py` sits at the bottom as shared vocabulary, and `cli.py` sits at the top as the orchestrator.

```mermaid
flowchart TD
    CLI["cli.py<br/>(Orchestrator & CLI Entrypoint)"]
    EVAL["evals/run_evals.py<br/>(Golden AI Eval Harness)"]

    ING["ingestion.py<br/>(5 Parsers + UTC Sort + SHA-256)"]
    SLA["sla_engine.py<br/>(Deterministic SLA Math)"]
    EXT["extractor.py<br/>(Verification Gate + Retry Loop)"]
    LLM["llm_client.py<br/>(Prompts + Mock/Gemini/OpenAI)"]
    REN["renderer.py<br/>(3 Audience Markdown Renderers)"]
    MOD["models.py<br/>(Dataclasses, Enums, Invariants)"]

    EVAL --> CLI
    EVAL --> ING & SLA & EXT & LLM & MOD

    CLI --> ING
    CLI --> SLA
    CLI --> LLM
    CLI --> EXT
    CLI --> REN
    CLI --> MOD

    EXT --> ING
    EXT --> LLM
    EXT --> SLA
    EXT --> MOD

    ING --> MOD
    SLA --> MOD
    LLM --> MOD
    REN --> MOD
```

**Why this layering makes editing easy:**
- Want to add a new cloud monitoring source (e.g., CloudWatch or Sentry)? Touch **only** `models.py` (enum) and `ingestion.py` (new parser).
- Want to change how credits or billing windows are calculated? Touch **only** `sla_engine.py`.
- Want to swap LLM providers or tune prompts? Touch **only** `llm_client.py`.
- Want to tighten AI safety/citation rules? Touch **only** `extractor.py`.
- Want to change report layout or add a 4th view (e.g., Slack summary)? Touch **only** `renderer.py`.

---

## 3. Runtime Call Sequence (What Happens When You Run `make run`)

```mermaid
sequenceDiagram
    actor User as Developer / CI / Cron
    participant CLI as cli.py
    participant ING as ingestion.py
    participant SLA as sla_engine.py
    participant EXT as extractor.py
    participant LLM as llm_client.py
    participant REN as renderer.py

    User->>CLI: python3 -m sla_analyzer.cli --incident-dir ... --out-dir ...
    CLI->>LLM: create_llm_client(provider, model)
    LLM-->>CLI: MockLLMClient / GeminiLLMClient / OpenAILLMClient

    CLI->>ING: ingest_incident_directory(incident_dir)
    Note over ING: Reads incident_manifest.json<br/>SHA-256 hashes each file<br/>Parses Datadog, PagerDuty, Slack, Zoom VTT, GDoc<br/>Sorts by (timestamp_utc, trust_tier, event_id)
    ING-->>CLI: IngestionResult(meta, artifacts, events, warnings)

    CLI->>SLA: load_sla_contract(sla_contract.json)
    SLA-->>CLI: SLAContract
    CLI->>SLA: evaluate_sla(incident_id, events, contract)
    Note over SLA: Pure Python math on Tier 1 Datadog buckets<br/>Qualifying vs Degraded mins, Uptime %, Credit Tier
    SLA-->>CLI: base_sla_eval (SLAEvaluation)

    CLI->>EXT: extract_and_verify_viewpoint(ingested, contract, base_sla_eval, llm_client)
    EXT->>LLM: build_extraction_prompts(meta, events, contract, base_sla_eval)
    LLM-->>EXT: (system_prompt, user_prompt)

    loop Attempt 1 .. max_retries + 1
        EXT->>LLM: extract_incident_json(system_prompt, user_prompt)
        LLM-->>EXT: raw_json dict
        EXT->>EXT: verify_and_parse_extraction(raw_json, event_index, contract)
        Note over EXT: Checks 100% of cited event_ids exist<br/>Checks all SLA exclusions covered<br/>On failure: appends exact error & retries once
    end

    EXT->>SLA: apply_exclusion_outcome(base_sla_eval, exclusion_checks)
    SLA-->>EXT: final_sla (credit=0% if any exclusion APPLIES)
    EXT->>EXT: _evaluate_review_flags(...)
    EXT-->>CLI: IncidentViewpoint (Single Canonical IR)

    CLI->>REN: render_all_viewpoints(viewpoint, event_index, artifacts)
    REN-->>CLI: {ENGINEERING: md, EXECUTIVE: md, VENDOR_CLAIM: md}

    CLI->>CLI: Write 3 Markdown reports + canonical_viewpoint.json
    CLI-->>User: Print summary & output file paths
```

---

## 4. Module-by-Module Ownership Reference

| Module | Responsibility | Key Entrypoints / Classes | Corresponding Tests |
| :--- | :--- | :--- | :--- |
| `src/sla_analyzer/models.py` | Shared immutable domain models & fail-fast schema invariants (rejects naive datetimes & uncited milestones). | `NormalizedEvent`, `SLAContract`, `SLAEvaluation`, `IncidentViewpoint`, `parse_utc()` | `tests/test_models.py` |
| `src/sla_analyzer/ingestion.py` | Reads `incident_manifest.json`, computes SHA-256 hashes, parses 5 raw formats, anchors Zoom `.vtt` offsets to UTC, sorts deterministically. | `ingest_incident_directory()`, `parse_datadog()`, `parse_pagerduty()`, `parse_slack()`, `parse_zoom_vtt()`, `parse_gdoc()` | `tests/test_ingestion.py` |
| `src/sla_analyzer/sla_engine.py` | Loads structured SLA contracts and runs 100% deterministic downtime/uptime/credit/deadline math. | `load_sla_contract()`, `evaluate_sla()`, `select_credit_pct()`, `apply_exclusion_outcome()` | `tests/test_sla_engine.py` |
| `src/sla_analyzer/llm_client.py` | Formats prompt with `[event_id \| Tier N \| UTC]` tags; defines `LLMClient` protocol + Mock, Gemini, and OpenAI REST adapters. | `build_extraction_prompts()`, `MockLLMClient`, `GeminiLLMClient`, `OpenAILLMClient`, `create_llm_client()` | `tests/test_live_adapters.py` |
| `src/sla_analyzer/extractor.py` | Runs LLM extraction, enforces citation referential integrity & exclusion coverage, executes self-correcting retry, computes human-review flags. | `extract_and_verify_viewpoint()`, `verify_and_parse_extraction()`, `CitationVerificationError` | `tests/test_extractor.py` |
| `src/sla_analyzer/renderer.py` | Projects ONE `IncidentViewpoint` into 3 tailored Markdown reports + Evidence Appendix + SHA-256 provenance table. | `render_all_viewpoints()`, `render_engineering_postmortem()`, `render_executive_brief()`, `render_vendor_sla_claim()` | `tests/test_renderer_cli.py` |
| `src/sla_analyzer/cli.py` | Parses CLI flags (`--incident-dir`, `--out-dir`, `--provider`, `--model`), orchestrates pipeline, writes outputs. | `run_pipeline()`, `main()` | `tests/test_renderer_cli.py` |

---

## 5. How to Run, Debug & Learn the Code Step-by-Step

### A. Day-to-Day Commands (from `sla_analyzer/`)
```bash
cd /Users/soheile/Desktop/myProgram/sla_analyzer

make test      # Run all 25 unit tests (~25ms)
make eval      # Run the 5-metric Golden AI Evaluation Scorecard
make run       # Run Scenario 1 (INC-2026-1208) -> output/inc_2026_1208/
make run-all   # Run all 3 contrasting scenarios -> output/
```

### B. Interactive Debugging in Your IDE (Breakpoints!)
Open the `sla_analyzer/` folder directly as your workspace in VS Code / Antigravity IDE, open the **Run and Debug** panel, and select any of the pre-configured profiles from `.vscode/launch.json`:
- `Debug CLI: Scenario 1 (Vendor Breach 10% Credit)`
- `Debug CLI: Scenario 2 (Customer Exclusion Blocks Credit)`
- `Debug Golden AI Evals`
- `Debug All Unit Tests`

**5 High-Value Breakpoints to Set (Do This Once to Master the Entire Pipeline!):**
1. **`ingestion.py` inside `parse_zoom_vtt()`** on `abs_utc = anchor_utc + start_offset` — inspect how `"00:06:30.000"` becomes `2026-12-08 14:18:30+00:00`.
2. **`sla_engine.py` inside `evaluate_sla()`** on `if error_rate >= contract.error_rate_threshold:` — watch each 5-min Datadog bucket get sorted into *qualifying* vs. *degraded* vs. *healthy*.
3. **`extractor.py` inside `extract_and_verify_viewpoint()`** right after `build_extraction_prompts(...)` — inspect `user_prompt` in the Debug Console to see the exact prompt sent to the LLM.
4. **`extractor.py` inside `verify_and_parse_extraction()`** on `_check_citations(...)` — see how every LLM citation is validated against `valid_ids`.
5. **`extractor.py` on `final_sla = apply_exclusion_outcome(...)`** while running **Scenario 2** — watch `credit_pct_eligible` drop from `10.0` to `0.0` when `customer_misconfiguration == APPLIES`!

### C. Quick Terminal Debugging with Python's Built-in `pdb`
```bash
PYTHONPATH=src python3 -m pdb -m sla_analyzer.cli \
  --incident-dir sample_data/inc_2026_1208 \
  --out-dir output/debug_run
```
Useful `pdb` keys: `b src/sla_analyzer/sla_engine.py:85` (set breakpoint), `c` (continue), `n` (next line), `s` (step into), `p variable_name` (print value), `q` (quit).

---

## 6. Four Hands-On Coding Exercises (Build Muscle Memory)

Try editing the code yourself in this order—running `make test && make eval` after each change:

1. **Exercise 1 (Easy — Renderer Edit):** In `src/sla_analyzer/renderer.py`, add a **"Monthly Error Budget Consumed"** row to `render_executive_brief()` showing `qualifying_downtime_minutes / allowed_downtime_minutes * 100`.
2. **Exercise 2 (Medium — New Data Rule):** Add an optional `monthly_fee_usd` field to `SLAContract` (`models.py` + `sla_engine.py`) and compute the exact **estimated dollar credit** (`monthly_fee_usd * credit_pct_eligible / 100`) in `SLAEvaluation` and `vendor_sla_claim.md`.
3. **Exercise 3 (Medium — Security Guardrail):** Create a `redact_pii(text: str) -> str` middleware function in `llm_client.py` (using `re.sub`) that masks email addresses, bearer tokens, and AWS-style keys inside `format_event_log_for_prompt()` before text is sent to `GeminiLLMClient` / `OpenAILLMClient`, and add a unit test in `tests/test_live_adapters.py`.
4. **Exercise 4 (Real LLM Benchmark):** Export a real `GEMINI_API_KEY` or `OPENAI_API_KEY` and run:
   ```bash
   PYTHONPATH=src python3 evals/run_evals.py --provider gemini
   ```
   Compare the live model's scorecard and generated `vendor_sla_claim.md` against `--provider mock`!

---

## 7. Publishing to GitHub & Landing in Production

### Step 1: Initialize & Push to GitHub
Run these commands inside `/Users/soheile/Desktop/myProgram/sla_analyzer`:

```bash
cd /Users/soheile/Desktop/myProgram/sla_analyzer
git init -b main
git add .
git status   # Verify output/ and .env are NOT staged!
git commit -m "feat: initial cloud incident & vendor SLA viewpoint analyzer"

# Create a new empty repository on GitHub (e.g., sla-incident-analyzer), then link & push:
git remote add origin https://github.com/<YOUR_USERNAME>/sla-incident-analyzer.git
git push -u origin main
```

Once pushed, `.github/workflows/ci.yml` automatically runs **every unit test, the golden AI evaluation suite, and all 3 CLI scenarios across Python 3.9, 3.11, and 3.12** on every push and pull request!

### Step 2: Path to Production (3 Progressive Stages)

| Stage | Architecture | What You Add on Top of This Repo |
| :--- | :--- | :--- |
| **Stage 1: Team CLI / Scheduled Job (Fastest Win)** | Build `Dockerfile` → run on **Google Cloud Run Jobs** or **AWS ECS Tasks** with secrets in Secret Manager (`GEMINI_API_KEY`). | Drop incident export bundles into a GCS/S3 bucket; container reads bucket, writes 3 Markdown reports + `canonical_viewpoint.json` back to bucket / Slack. |
| **Stage 2: Event-Driven Automation (Live APIs)** | Add a lightweight **FastAPI** webhook listener receiving PagerDuty `incident.resolved` events → enqueue durable job (**Temporal** or Cloud Tasks). | Replace file readers in `ingestion.py` with live OAuth API fetchers (Datadog, PagerDuty, Slack, Zoom Cloud, Google Docs) + persist `RAW_ARTIFACT` & `NORMALIZED_EVENT` to **PostgreSQL** (`docs/DATA_MODEL.md`). |
| **Stage 3: Enterprise Production Platform** | Add human-in-the-loop review UI, PII redaction middleware, monthly multi-incident SLA rollup job, and CI regression evals on real anonymized incidents. | Incident Commander reviews flagged citations in browser and clicks **Approve** to export the final Vendor SLA Credit Claim PDF / Google Doc. |
