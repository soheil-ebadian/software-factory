"""CLI for loading incidents into the Hive-style lakehouse & running DB-backed analysis (Step 2).

Examples:
  PYTHONPATH=src python3 -m sla_analyzer.db_cli load --sample-root sample_data --lakehouse lakehouse
  PYTHONPATH=src python3 -m sla_analyzer.db_cli list --lakehouse lakehouse
  PYTHONPATH=src python3 -m sla_analyzer.db_cli analyze --incident-id INC-2026-1208 --lakehouse lakehouse
  PYTHONPATH=src python3 -m sla_analyzer.db_cli analyze-all --lakehouse lakehouse
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Dict, Optional, Tuple

from sla_analyzer.extractor import extract_and_verify_viewpoint
from sla_analyzer.llm_client import LLMClient, create_llm_client
from sla_analyzer.models import Audience, IncidentViewpoint
from sla_analyzer.renderer import render_all_viewpoints
from sla_analyzer.sla_engine import evaluate_sla
from sla_analyzer.storage import HiveSQLiteRepository, IncidentRepository


def analyze_incident_from_db(
    repo: IncidentRepository,
    incident_id: str,
    llm_client: Optional[LLMClient] = None,
    out_dir: Optional[Path] = None,
) -> Tuple[IncidentViewpoint, Dict[Audience, str]]:
    """Run the full hybrid SLA pipeline reading strictly from the database."""
    ingested, contract = repo.load_incident_for_analysis(incident_id)
    base_sla = evaluate_sla(incident_id=incident_id, events=ingested.events, contract=contract)
    client = llm_client or create_llm_client("mock")
    viewpoint = extract_and_verify_viewpoint(
        ingestion_result=ingested,
        contract=contract,
        sla_evaluation=base_sla,
        llm_client=client,
    )
    rendered = render_all_viewpoints(viewpoint, ingested.event_index, ingested.artifacts)
    repo.save_analysis_result(viewpoint, rendered)

    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "engineering_postmortem.md").write_text(rendered[Audience.ENGINEERING], encoding="utf-8")
        (out_dir / "executive_brief.md").write_text(rendered[Audience.EXECUTIVE], encoding="utf-8")
        (out_dir / "vendor_sla_claim.md").write_text(rendered[Audience.VENDOR_CLAIM], encoding="utf-8")

    return viewpoint, rendered


def main() -> None:
    parser = argparse.ArgumentParser(description="Hive-style Lakehouse & SLA Warehouse CLI.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_load = sub.add_parser("load", help="Load all incident folders under --sample-root into the Hive lakehouse.")
    p_load.add_argument("--sample-root", type=Path, required=True)
    p_load.add_argument("--lakehouse", type=Path, required=True)

    p_list = sub.add_parser("list", help="List incidents stored in the warehouse.")
    p_list.add_argument("--lakehouse", type=Path, required=True)
    p_list.add_argument("--year", type=int, default=None)
    p_list.add_argument("--month", type=int, default=None)

    p_analyze = sub.add_parser("analyze", help="Analyze a single incident directly from the warehouse.")
    p_analyze.add_argument("--incident-id", required=True)
    p_analyze.add_argument("--lakehouse", type=Path, required=True)
    p_analyze.add_argument("--out-dir", type=Path, default=None)
    p_analyze.add_argument("--provider", choices=["mock", "litellm", "gemini", "openai"], default="mock")
    p_analyze.add_argument("--model", type=str, default=None)

    p_all = sub.add_parser("analyze-all", help="Analyze every incident in the warehouse and print monthly rollup.")
    p_all.add_argument("--lakehouse", type=Path, required=True)
    p_all.add_argument("--provider", choices=["mock", "litellm", "gemini", "openai"], default="mock")
    p_all.add_argument("--model", type=str, default=None)

    args = parser.parse_args()
    repo = HiveSQLiteRepository(args.lakehouse)

    if args.command == "load":
        manifests = sorted(args.sample_root.glob("*/incident_manifest.json"))
        if not manifests:
            raise SystemExit(f"No incident_manifest.json files found under {args.sample_root}")
        for m in manifests:
            summary = repo.ingest_and_store_incident(m.parent)
            print(
                f"Loaded {summary['incident_id']}: {summary['artifacts_loaded']} artifacts, "
                f"{summary['events_loaded']} events -> {summary['partitions_written']} Hive partitions "
                f"({summary['partition_key']})"
            )

    elif args.command == "list":
        rows = repo.list_incidents(year=args.year, month=args.month)
        for r in rows:
            credit = f"{r['credit_pct_eligible']:.1f}%" if r["credit_pct_eligible"] is not None else "not analyzed"
            print(
                f"{r['incident_id']} | {r['event_year']:04d}-{r['event_month']:02d} | "
                f"{r['vendor_name']} / {r['service_name']} ({r['region']}) | "
                f"events={r['event_count']} | credit={credit}"
            )

    elif args.command == "analyze":
        client = create_llm_client(args.provider, model=args.model)
        vp, _ = analyze_incident_from_db(repo, args.incident_id, llm_client=client, out_dir=args.out_dir)
        ev = vp.sla_evaluation
        print(
            f"Analyzed {vp.incident_id} FROM DB: {ev.qualifying_downtime_minutes}m qualifying / "
            f"{ev.total_impact_minutes}m total | Uptime={ev.achieved_uptime_pct:.4f}% | "
            f"Breached={ev.sla_breached} | Blocking={ev.exclusions_blocking} | Credit={ev.credit_pct_eligible:.1f}%"
        )

    elif args.command == "analyze-all":
        client = create_llm_client(args.provider, model=args.model)
        incidents = repo.list_incidents()
        for r in incidents:
            vp, _ = analyze_incident_from_db(repo, r["incident_id"], llm_client=client)
            ev = vp.sla_evaluation
            print(
                f"  - {vp.incident_id}: {ev.qualifying_downtime_minutes}m qualifying | "
                f"Uptime={ev.achieved_uptime_pct:.4f}% | Breached={ev.sla_breached} | "
                f"Blocking={ev.exclusions_blocking} | Credit={ev.credit_pct_eligible:.1f}%"
            )
        if incidents:
            yr, mo = incidents[0]["event_year"], incidents[0]["event_month"]
            print(f"\n=== Monthly Hive Analytical Rollup ({yr:04d}-{mo:02d}) ===")
            for row in repo.monthly_sla_summary(yr, mo):
                print(
                    f"  {row['vendor_name']} | {row['service_name']} ({row['region']}): "
                    f"incidents={row['incident_count']}, qualifying_mins={row['total_qualifying_minutes']}, "
                    f"max_credit={row['max_credit_pct_eligible']:.1f}%"
                )


if __name__ == "__main__":
    main()
