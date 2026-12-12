"""Starter entrypoint for {{PROJECT_NAME}} (Golden Path template)."""

from __future__ import annotations

import os
from typing import Dict


def health() -> Dict[str, str]:
    """Return service health & configured LiteLLM alias."""
    return {
        "status": "ok",
        "service": "{{PROJECT_NAME}}",
        "llm_alias": os.environ.get("LLM_MODEL_ALIAS", "{{PROJECT_NAME}}-default"),
        "litellm_base_url": os.environ.get("LITELLM_BASE_URL", "http://litellm.platform.svc.cluster.local:4000/v1"),
    }


if __name__ == "__main__":
    print(health())
