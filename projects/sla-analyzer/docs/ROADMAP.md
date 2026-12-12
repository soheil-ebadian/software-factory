# Progressive Build Roadmap: From Python CLI to K8s + ArgoCD + LiteLLM + MCP Platform

This roadmap grows `sla_analyzer` **one small, runnable milestone at a time** so you can learn, debug, and verify every layer before adding the next.

```text
Phase 0 (DONE)  Core Python Library, CLI, Unit Tests & Golden Evals
   │
   ▼
Phase 1         Hive-Style Analytical Database (Data Layer + Loader)
   │            • Hive-style partitioned storage: year=YYYY/month=MM/source=<src>/
   │            • SQL repository layer (SQLite/DuckDB locally, Hive/Trino-ready interface)
   │            • Load all 3 mock incidents into DB; analyzer reads FROM DB instead of raw files
   ▼
Phase 2         Service + Trigger + Interactive Web UI
   │            • HTTP API service (GET /incidents, POST /analyze, POST /triggers/webhook)
   │            • Simple web UI to browse incidents in DB, trigger analysis, inspect 3 viewpoints
   ▼
Phase 3         LiteLLM Governance Proxy
   │            • Route all LLM calls through LiteLLM Proxy (OpenAI-compatible base_url)
   │            • Centralized virtual keys, spend caps, rate limits, fallback models & audit logs
   ▼
Phase 4         MCP Server (Model Context Protocol)
   │            • Expose analyzer + Hive DB queries as MCP tools (list_incidents, run_sla_analysis, etc.)
   │            • Connect directly to your AI IDE/agent to run analyses via natural language
   ▼
Phase 5         Kubernetes (k8s) Local Cluster Deployment
   │            • Clean k8s manifests (Namespace, Deployment, Service, ConfigMap, Secret, PVC)
   │            • Deploy SLA Service + LiteLLM Proxy + DB in local k8s (Kind / Minikube / Docker Desktop)
   ▼
Phase 6         GitOps with ArgoCD + GitHub
                • Kustomize/Helm dev & prod overlays + ArgoCD Application manifest
                • Push to GitHub -> GitHub Actions tests -> ArgoCD auto-syncs Kubernetes
```

---

## Learning Focus Per Phase

| Phase | Core Engineering Skill You Practice | What You Can Demo at the End |
| :--- | :--- | :--- |
| **Phase 1** | Hive-style partitioning (`year=/month=/source=`), SQL analytical queries, Repository pattern | Run SQL against Hive-partitioned incident data and trigger analysis straight from the DB |
| **Phase 2** | REST API design, webhook triggers, async job status, lightweight frontend calling backend | Click an incident in a browser UI (or fire a curl webhook trigger) and watch the 3 viewpoints render |
| **Phase 3** | AI Governance with LiteLLM (budget limits, model routing, spend logs, zero hardcoded vendor keys) | Swap Gemini/OpenAI in LiteLLM config without changing a single line of Python |
| **Phase 4** | MCP tool schemas, agent-to-service integration, structured tool outputs | Ask an AI assistant *"Check INC-2026-1208 against our SLA"* and watch it call your MCP server |
| **Phase 5** | Kubernetes pods, deployments, services, health probes (`/healthz`), secrets & volumes | `kubectl get pods` showing your full stack running cleanly in Kubernetes |
| **Phase 6** | GitOps declarative infra, ArgoCD sync & drift detection | Change a config in GitHub and watch ArgoCD automatically reconcile your cluster |
