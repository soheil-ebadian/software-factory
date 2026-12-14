# LiteLLM Governance & Plug-and-Play Router (`platform/litellm/`)

Central AI gateway for `software-factory`. Every project under `projects/` sends OpenAI-compatible requests to LiteLLM using **logical model aliases** instead of hardcoded vendor models or master API keys.

## Files
- `litellm-config.yaml` — Maps logical aliases (`sla-fast-extract`, `sla-deep-reason`, `sla-claude-reason`, `factory-default`) to Gemini, OpenAI, or Anthropic with automatic fallbacks.
- `governance_policy.json` — Declarative per-project monthly dollar caps and RPM/TPM limits.
- `docker-compose.yml` — Runs LiteLLM (`:4000`) + `sla-analyzer` (`:8000`) together locally or in Google Cloud Shell.

## Run Locally / in Google Cloud Shell
```bash
# Export at least one upstream provider key (only LiteLLM reads it; app containers never see it)
export GEMINI_API_KEY="your-key"
export LITELLM_MASTER_KEY="sk-factory-dev"

# Start LiteLLM (:4000) + SLA Analyzer Service (:8000)
make up-litellm
```
Then open Cloud Shell **Web Preview on port 8000**, select **`Provider: litellm (governed proxy)`** and alias **`sla-fast-extract`** (or **`sla-deep-reason`**), and click **Run SLA Analysis**!

## How to Swap Models Without Touching Python Code
Edit `litellm-config.yaml`: change `sla-fast-extract` from `gemini/gemini-2.5-flash` to `openai/gpt-4o-mini` or `anthropic/claude-sonnet-4-20250514`, restart LiteLLM (or let ArgoCD sync it in Step 7), and run `evals/run_evals.py --provider litellm` to benchmark the new model against the Golden Scorecard.
