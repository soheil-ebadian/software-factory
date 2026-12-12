# ArgoCD GitOps Control Plane (`platform/argocd/`)

**Status:** Scaffolded in Step 1 · Deployed in **Step 7**.

Will contain `root-apps.yaml` implementing the **App-of-Apps** pattern (`prune: true`, `selfHeal: true`) watching:
- `platform/` (LiteLLM, Crossplane, MCP Gateway, OTel)
- `projects/*/k8s` (automatically onboarding every new project created under `projects/`)
