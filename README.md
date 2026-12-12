# Software Factory — Reusable Multi-Cloud & AI Internal Developer Platform

A reusable **1-person startup Software Factory** combining modern Platform Engineering (`platform/`) with pluggable single- and multi-microservice AI products (`projects/`).

## Core Architecture
- **`platform/` (Build Once, Reuse Forever):**
  - `argocd/` — GitOps App-of-Apps syncing all platform components and projects
  - `crossplane/` — Multi-cloud infrastructure APIs (GCP + AWS DBs, buckets, networking via XRDs & Compositions)
  - `litellm/` — Plug-and-play LLM governance router (per-project & per-step model aliases, virtual keys, spend caps, fallbacks)
  - `mcp-gateway/` — Unified Model Context Protocol gateway for AI agents
  - `port/` — Port Internal Developer Portal blueprints & self-service scaffolding actions
  - `observability/` — OpenTelemetry Collector → Grafana Cloud (traces, metrics & LLM token FinOps)
  - `templates/` — Golden Path project templates (`make new-project NAME=<app>`)
- **`projects/` (Pluggable Products):**
  - `projects/sla-analyzer/` — **Flagship Product #1:** Hybrid AI + deterministic Cloud Incident & Vendor SLA Viewpoint Analyzer

## New Collaborator? Start Here!
Read **[docs/ONBOARDING_RUNBOOK.md](docs/ONBOARDING_RUNBOOK.md)** for full setup, debugging, project scaffolding, Crossplane infra claims, LiteLLM model requests, and PR rules.

## Quickstart Commands
```bash
make help                     # List all available factory commands
make test                     # Run unit tests across projects
make eval                     # Run Golden AI Evaluation Scorecard
make run-sla                  # Run Flagship Product #1 (INC-2026-1208)
make new-project NAME=my-app  # Scaffold a brand-new AI microservice from Golden Path
```
