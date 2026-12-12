#!/usr/bin/env python3
"""Golden Path project scaffolder for software-factory.

Copies `platform/templates/python-ai-service/` into `projects/<name>/`, renders
project/package placeholders, and prints the exact checklist to wire the new
project into LiteLLM, Crossplane, ArgoCD, and Port.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{1,38}[a-z0-9]$")


def scaffold_project(name: str, repo_root: Path, dest_root: Path) -> Path:
    if not SLUG_RE.match(name):
        raise ValueError(
            f"Invalid project name '{name}'. Use lowercase letters, digits, and hyphens "
            "(e.g., 'billing-agent', 'ops-copilot')."
        )

    template_dir = repo_root / "platform" / "templates" / "python-ai-service"
    if not template_dir.exists():
        raise FileNotFoundError(f"Template directory missing: {template_dir}")

    target_dir = dest_root / name
    if target_dir.exists():
        raise FileExistsError(f"Target project already exists: {target_dir}")

    package_name = name.replace("-", "_")
    replacements = {
        "{{PROJECT_NAME}}": name,
        "{{PACKAGE_NAME}}": package_name,
    }

    for src_path in sorted(template_dir.rglob("*")):
        rel_str = str(src_path.relative_to(template_dir))
        for key, val in replacements.items():
            rel_str = rel_str.replace(key, val)
        dst_path = target_dir / rel_str

        if src_path.is_dir():
            dst_path.mkdir(parents=True, exist_ok=True)
        else:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            content = src_path.read_text(encoding="utf-8")
            for key, val in replacements.items():
                content = content.replace(key, val)
            dst_path.write_text(content, encoding="utf-8")

    return target_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="Scaffold a new project from the Golden Path.")
    parser.add_argument("--name", required=True, help="Lowercase hyphenated project name (e.g., billing-agent)")
    parser.add_argument(
        "--dest-root",
        type=Path,
        default=None,
        help="Optional override destination root (defaults to <repo_root>/projects).",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    dest_root = args.dest_root or (repo_root / "projects")

    try:
        created = scaffold_project(args.name, repo_root, dest_root)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)

    pkg = args.name.replace("-", "_")
    print(f"Scaffolded new project at: {created}")
    print("\nNext steps:")
    print(f"  1. Run starter tests:  PYTHONPATH={created}/src python3 -m unittest discover -s {created}/tests -v")
    print(f"  2. Add LLM alias:      Register '{args.name}-default' in platform/litellm/ (Step 4)")
    print(f"  3. Claim cloud DB:     Add a Crossplane claim in {created}/k8s/database.yaml (Step 7)")
    print(f"  4. Deploy via GitOps:  Open PR -> CI verifies -> ArgoCD syncs namespace '{args.name}'")
    print(f"  5. Package import:     import {pkg}")


if __name__ == "__main__":
    main()
