# Cloud Incident & Vendor SLA Viewpoint Analyzer

A runnable, zero-dependency Python 3.9+ AI engineering reference system that ingests multi-source cloud incident evidence (**Datadog, PagerDuty, Slack, Zoom `.vtt`, Google Docs**), evaluates contractual **Cloud Vendor SLAs** deterministically, and renders **three citation-backed viewpoints** (Engineering Postmortem, Executive Brief, Vendor SLA Credit Claim) from one canonical analysis.

---

## Project Documentation
- **Code Architecture, Module Interactions & Debugging Guide:** `docs/CODE_ARCHITECTURE_GUIDE.md`
- **Product Requirements:** `docs/PRD.md`
- **Engineering Requirements:** `docs/ERD.md`
- **System Design & Architecture:** `docs/SYSTEM_DESIGN.md`
- **Database Data Model (Entity-Relationship):** `docs/DATA_MODEL.md`
- **Interview Prep & Talking Points:** `docs/INTERVIEW_GUIDE.md`

---

## Architecture at a Glance
1. **Ingestion & Normalization (`src/sla_analyzer/ingestion.py`)** — Hashes raw files (`SHA-256`), converts Slack Unix epochs & Zoom relative `.vtt` cues to UTC, assigns explicit **Trust Tiers** (`Tier 1 Telemetry > Tier 2 Docs > Tier 3 Chatter`), and assigns stable `event_id` citation keys.
2. **Deterministic SLA Engine (`src/sla_analyzer/sla_engine.py`)** — Computes qualifying 5-minute downtime intervals (`>= 5%` errors) vs. degraded non-qualifying impact (`1%–5%`), calendar-month minutes, exact monthly uptime %, credit tier, and 30-day filing deadline purely in Python.
3. **LLM Extraction + Verification Gate (`src/sla_analyzer/llm_client.py`, `extractor.py`)** — Extracts milestones, root cause, ruled-out red herrings, cross-source discrepancies, and SLA exclusion verdicts, then runs a deterministic **Citation Verifier** with a self-correcting retry loop and `requires_human_review` escalation flags.
4. **Multi-Audience Renderer (`src/sla_analyzer/renderer.py`)** — Projects one canonical `IncidentViewpoint` into 3 consistent Markdown reports with an auto-generated Evidence Appendix.

---

## Quickstart Commands

Run from `/Users/soheile/Desktop/myProgram/sla_analyzer`:

### 1. Run the Full Pipeline (Offline Deterministic Mode — No API Keys Needed)
```bash
PYTHONPATH=src python3 -m sla_analyzer.cli \
  --incident-dir sample_data/inc_2026_1208 \
  --out-dir output/inc_2026_1208
```

### 2. Run with a Live LLM (Gemini or OpenAI)
```bash
# Using Google Gemini
export GEMINI_API_KEY="your-key-here"
PYTHONPATH=src python3 -m sla_analyzer.cli \
  --incident-dir sample_data/inc_2026_1208 \
  --out-dir output/inc_2026_1208_gemini \
  --provider gemini

# Or using OpenAI
export OPENAI_API_KEY="your-key-here"
PYTHONPATH=src python3 -m sla_analyzer.cli \
  --incident-dir sample_data/inc_2026_1208 \
  --out-dir output/inc_2026_1208_openai \
  --provider openai
```

### 3. Run All Unit Tests
```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

### 4. Run the Golden AI Evaluation Suite
```bash
# Offline benchmark
PYTHONPATH=src python3 evals/run_evals.py --provider mock

# Evaluate a live LLM against the exact same golden scorecard
PYTHONPATH=src python3 evals/run_evals.py --provider gemini
```
