#!/usr/bin/env python3
"""Zero-dependency Kubernetes manifest & Software Factory governance validator.

Validates every YAML manifest under `platform/*/k8s/` and `projects/*/k8s/`:
  1. Every document has `apiVersion`, `kind`, and `metadata.name`.
  2. Every `Deployment` declares resource `limits` and health probes.
  3. Governance Guardrail: No Deployment under `projects/` may inject raw vendor
     LLM master keys (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`).
     All app pods MUST route through LiteLLM Proxy (`LITELLM_API_KEY`).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import List

FORBIDDEN_PROJECT_KEYS = ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")


def validate_manifest(path: Path, repo_root: Path) -> List[str]:
    errors: List[str] = []
    rel = path.relative_to(repo_root)
    text = path.read_text(encoding="utf-8")

    docs = [d.strip() for d in re.split(r"^---\s*$", text, flags=re.MULTILINE) if d.strip()]
    if not docs:
        return [f"{rel}: empty YAML file"]

    is_project_manifest = str(rel).startswith("projects/")

    for idx, doc in enumerate(docs, start=1):
        if "apiVersion:" not in doc:
            errors.append(f"{rel} (doc #{idx}): missing apiVersion")
        if "kind:" not in doc:
            errors.append(f"{rel} (doc #{idx}): missing kind")
        if "metadata:" not in doc or "name:" not in doc:
            errors.append(f"{rel} (doc #{idx}): missing metadata.name")

        if re.search(r"^kind:\s*Deployment\s*$", doc, flags=re.MULTILINE):
            if "limits:" not in doc:
                errors.append(f"{rel} (doc #{idx}): Deployment missing resources.limits")
            if "livenessProbe:" not in doc and "readinessProbe:" not in doc:
                errors.append(f"{rel} (doc #{idx}): Deployment missing health probes")
            if is_project_manifest:
                for forbidden in FORBIDDEN_PROJECT_KEYS:
                    if forbidden in doc:
                        errors.append(
                            f"{rel} (doc #{idx}): GOVERNANCE VIOLATION — project Deployment "
                            f"references raw vendor key '{forbidden}'. Route via LiteLLM instead."
                        )

    return errors


def main() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    manifests = sorted(
        list(repo_root.glob("platform/*/k8s/*.yaml"))
        + list(repo_root.glob("projects/*/k8s/*.yaml"))
    )
    if not manifests:
        print("No Kubernetes manifests found to validate.")
        sys.exit(1)

    all_errors: List[str] = []
    for path in manifests:
        all_errors.extend(validate_manifest(path, repo_root))

    if all_errors:
        print("K8s Manifest & Governance Validation FAILED:")
        for err in all_errors:
            print(f"  - {err}")
        sys.exit(1)

    print(f"Validated {len(manifests)} Kubernetes manifests — ALL GOVERNANCE CHECKS PASSED")


if __name__ == "__main__":
    main()
