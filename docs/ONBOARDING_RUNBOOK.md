# Collaborator Onboarding Runbook — `software-factory`

Welcome! This runbook gives any new engineer or collaborator everything needed to understand, run, debug, and contribute to `software-factory`—whether you are improving a shared platform capability (`platform/`) or launching a new AI product (`projects/`).

---

## 1. Mental Model: Two Planes, One Repo

| Folder | Who Owns It / What Goes Here | Examples |
| :--- | :--- | :--- |
| **`platform/`** | Shared infrastructure, governance & Golden Paths built once and reused across every project. | ArgoCD App-of-Apps, **Crossplane Multi-Cloud (GCP + AWS)** DB/Bucket APIs, LiteLLM governance proxy, MCP gateway, Port IDP blueprints, OTel observability, Golden Path templates. |
| **`projects/`** | Independent products/apps (single-service or multi-microservice + DB + network). Each deploys into its own Kubernetes namespace. | `projects/sla-analyzer/` (Flagship Product #1), plus any future project scaffolded via `make new-project`. |

**Golden Rule:** Application code under `projects/` MUST NEVER hardcode cloud vendor credentials or raw LLM master keys. Always consume databases via Crossplane claims (`k8s/database.yaml`) and LLMs via LiteLLM logical aliases (`platform/litellm/`).

---

## 2. Prerequisites & 5-Minute Local Setup

### Required Today (Steps 1–3)
- **Git** & **Python 3.9+** (`python3 --version`)
- **Make** (`make --version`)

### Required Later (Steps 4–8)
- **Docker** (container builds & LiteLLM proxy)
- **kubectl** + **Kind** or **GKE CLI (`gcloud`)** (Kubernetes & ArgoCD)
- Optional: `GEMINI_API_KEY` or `OPENAI_API_KEY` for live LLM runs (offline `mock` mode needs zero keys)

### Clone & Verify Locally
```bash
git clone https://github.com/<OWNER>/software-factory.git
cd software-factory

# 1. Verify all unit tests pass (no API keys needed)
make test

# 2. Verify Golden AI Evaluation Scorecard passes (100% math + 100% citations)
make eval

# 3. Run Flagship Product #1 (sla-analyzer) on synthetic incident data
make run-sla
```

If all 3 commands exit `0`, your local environment is healthy.

---

## 3. How to Add a Brand-New Project to the Factory (60 Seconds)

Use the built-in Golden Path scaffolder (which Port IDP will also invoke in Step 8):

```bash
make new-project NAME=billing-agent
```

This automatically creates `projects/billing-agent/` with:
- Standard `src/billing_agent/` package layout + `/health` endpoint starter
- Unit test harness (`tests/test_health.py`)
- Non-root `Dockerfile`
- Kubernetes manifests (`k8s/deployment.yaml`) pre-configured for namespace `billing-agent`

### Checklist to Take a New Project to Production
1. **Write Business Logic + Tests + AI Evals:** Every AI project must include a deterministic verification test or golden eval in CI before merging.
2. **Register LLM Aliases (`platform/litellm/`):** Never hardcode a vendor model name in Python. Add logical aliases (e.g., `billing-fast`, `billing-deep`) and a monthly spend cap in `platform/litellm/`.
3. **Claim Multi-Cloud Infrastructure (`platform/crossplane/`):** Need a Postgres DB on GCP Cloud SQL or AWS RDS? Drop a 10-line Crossplane claim (`cloud: gcp` or `cloud: aws`) into `projects/<name>/k8s/database.yaml`—do NOT provision databases manually in the cloud console.
4. **Register MCP Tools (Optional, `platform/mcp-gateway/`):** If AI agents should interact with your service, add a FastMCP server and register its endpoint.
5. **Open a Pull Request:** GitHub Actions runs unit tests + evals + container build. Once merged to `main`, ArgoCD automatically reconciles `projects/<name>/k8s/` into Kubernetes.

---

## 4. How to Debug Existing Projects

- **IDE Breakpoints:** Open `projects/sla-analyzer/` in VS Code / Antigravity IDE and run any profile in `.vscode/launch.json`.
- **Architecture Deep Dive:** Read `projects/sla-analyzer/docs/CODE_ARCHITECTURE_GUIDE.md` for import graphs, sequence diagrams, and 5 recommended breakpoints.
- **Terminal `pdb`:**
  ```bash
  PYTHONPATH=projects/sla-analyzer/src python3 -m pdb -m sla_analyzer.cli \
    --incident-dir projects/sla-analyzer/sample_data/inc_2026_1208 \
    --out-dir projects/sla-analyzer/output/debug
  ```

---

## 5. Secrets, Security & Contribution Guardrails

1. **NEVER commit `.env`, API keys, or GitHub PATs.** Copy `.env.example` to `.env` locally (`.env` is gitignored). In Kubernetes, secrets are injected via Workload Identity / Secret Manager.
2. **Branching & PRs:** Always work on a feature branch (`git checkout -b feat/<short-name>`), never push directly to `main`.
3. **CI Must Stay Green:** Every PR must pass `make test` and `make eval` before merge.
4. **Multi-Microservice Expansion:** If a single project grows into multiple microservices, organize it cleanly inside its own project folder:
   ```text
   projects/<app>/
   ├── services/api/
   ├── services/worker/
   └── k8s/ (Deployment per service + database.yaml + network-policy.yaml)
   ```
5. **Keep Docs & Runbooks Synced:** Whenever you add a new platform capability (LiteLLM route, Crossplane XRD, MCP server), update the corresponding `platform/<component>/README.md` and this runbook in the same PR.
