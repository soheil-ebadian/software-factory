"""End-to-end runnable CLI for Cloud Incident & SLA Viewpoint Analyzer."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Optional

from sla_analyzer.extractor import extract_and_verify_viewpoint
from sla_analyzer.ingestion import IngestionResult, ingest_incident_directory
from sla_analyzer.llm_client import LLMClient, MockLLMClient, create_llm_client
from sla_analyzer.models import Audience, IncidentViewpoint
from sla_analyzer.renderer import render_all_viewpoints
from sla_analyzer.sla_engine import evaluate_sla, load_sla_contract


@dataclass(frozen=True)
class PipelineRunOutput:
    ingestion: IngestionResult
    viewpoint: IncidentViewpoint
    output_files: Dict[str, Path]


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, Enum):
        return obj.value
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def run_pipeline(
    incident_dir: Path,
    out_dir: Path,
    llm_client: Optional[LLMClient] = None,
) -> PipelineRunOutput:
    """Run all 5 pipeline stages and write canonical JSON + 3 audience Markdown reports."""
    # 1. Ingestion & UTC Normalization
    ingested = ingest_incident_directory(incident_dir)

    # 2. Structured SLA Contract + Deterministic Calculation
    sla_file = ingested.incident_meta.get("sla_contract_file", "sla_contract.json")
    contract = load_sla_contract(incident_dir / sla_file)
    base_sla_eval = evaluate_sla(
        incident_id=ingested.incident_meta["incident_id"],
        events=ingested.events,
        contract=contract,
    )

    # 3. LLM Fact/Timeline/Exclusion Extraction + Verification Gate
    client: LLMClient = llm_client or MockLLMClient()
    viewpoint = extract_and_verify_viewpoint(
        ingestion_result=ingested,
        contract=contract,
        sla_evaluation=base_sla_eval,
        llm_client=client,
    )

    # 4. Multi-Audience Rendering from Single Canonical IR
    rendered = render_all_viewpoints(viewpoint, ingested.event_index, ingested.artifacts)

    out_dir.mkdir(parents=True, exist_ok=True)
    file_map = {
        Audience.ENGINEERING: out_dir / "engineering_postmortem.md",
        Audience.EXECUTIVE: out_dir / "executive_brief.md",
        Audience.VENDOR_CLAIM: out_dir / "vendor_sla_claim.md",
    }

    written: Dict[str, Path] = {}
    for audience, path in file_map.items():
        path.write_text(rendered[audience], encoding="utf-8")
        written[audience.value] = path

    canonical_path = out_dir / "canonical_viewpoint.json"
    canonical_path.write_text(
        json.dumps(viewpoint.to_dict(), indent=2, default=_json_default),
        encoding="utf-8",
    )
    written["canonical_json"] = canonical_path

    return PipelineRunOutput(
        ingestion=ingested,
        viewpoint=viewpoint,
        output_files=written,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Analyze multi-source cloud incident evidence against a vendor SLA."
    )
    parser.add_argument(
        "--incident-dir",
        type=Path,
        required=True,
        help="Path to directory containing incident_manifest.json and source files.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="Output directory for the 3 Markdown viewpoints and canonical JSON.",
    )
    parser.add_argument(
        "--provider",
        choices=["mock", "litellm", "gemini", "openai"],
        default="mock",
        help="LLM provider adapter to use (default: mock for deterministic offline runs).",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Optional override model name for gemini/openai providers.",
    )
    args = parser.parse_args()

    client = create_llm_client(provider=args.provider, model=args.model)
    result = run_pipeline(args.incident_dir, args.out_dir, llm_client=client)
    ev = result.viewpoint.sla_evaluation

    print(f"Incident: {result.viewpoint.incident_id} — {result.viewpoint.title}")
    print(f"Ingested: {len(result.ingestion.artifacts)} raw artifacts -> {len(result.ingestion.events)} UTC events")
    print(
        f"SLA Math: {ev.qualifying_downtime_minutes}m qualifying / {ev.total_impact_minutes}m total impact "
        f"| Uptime: {ev.achieved_uptime_pct:.4f}% | Breached: {ev.sla_breached} "
        f"| Eligible Credit: {ev.credit_pct_eligible:.1f}%"
    )
    print(f"Human Review Flagged: {result.viewpoint.requires_human_review}")
    for key, path in result.output_files.items():
        print(f"  - {key}: {path}")


if __name__ == "__main__":
    main()
