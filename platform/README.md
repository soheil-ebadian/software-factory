# Shared Software Factory (`platform/`)

Shared platform engineering capabilities built once and reused across every project under `projects/`.

| Component | Role | Build Step |
| :--- | :--- | :--- |
| `templates/` | Golden Path scaffolds (`python-ai-service`) used by `make new-project` & Port | Step 1 (Active) |
| `litellm/` | Plug-and-play per-project & per-step LLM router, virtual keys, budgets & audit logs | Step 4 |
| `mcp-gateway/` | Central MCP endpoint exposing project tools to AI agents & IDEs | Step 5 |
| `argocd/` | GitOps App-of-Apps auto-discovering `platform/` and `projects/*/k8s` | Step 7 |
| `crossplane/` | Multi-cloud infra APIs (GCP Cloud SQL / GCS & AWS RDS / S3 via XRDs) | Step 7 |
| `port/` | Port Internal Developer Portal blueprints & self-service actions | Step 8 |
| `observability/` | OpenTelemetry Collector → Grafana Cloud traces & LLM FinOps | Step 8 |
