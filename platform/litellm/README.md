# LiteLLM Governance & Plug-and-Play Router (`platform/litellm/`)

**Status:** Scaffolded in Step 1 · Implemented in **Step 4**.

Will provide:
- Declarative `litellm-config.yaml` mapping **per-project & per-step logical aliases** (e.g., `sla-fast-extract`, `sla-deep-reason`, `<new-project>-default`) to any upstream LLM (Gemini, OpenAI, Anthropic, local Ollama)
- Scoped virtual API keys with hard monthly dollar caps & rate limits
- Automatic provider fallbacks and centralized audit logging
