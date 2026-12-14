"""Golden evaluation harness measuring PRD/ERD quality targets.

Run against either the offline deterministic MockLLMClient or a live provider
(--provider gemini | openai) to compare extraction quality against the golden
benchmark incident (INC-2026-1208).
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import List

from sla_analyzer.cli import run_pipeline
from sla_analyzer.extractor import CitationVerificationError, extract_and_verify_viewpoint
from sla_analyzer.ingestion import ingest_incident_directory
from sla_analyzer.llm_client import create_llm_client
from sla_analyzer.models import ExclusionVerdict, parse_utc
from sla_analyzer.sla_engine import evaluate_sla, load_sla_contract

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data" / "inc_2026_1208"
CITATION_RE = re.compile(r"`\[([a-z]+-\d+)\]`")


@dataclass(frozen=True)
class EvalMetric:
    name: str
    passed: bool
    score_display: str
    detail: str


class _HallucinatingLLM:
    def extract_incident_json(self, system_prompt: str, user_prompt: str):
        del system_prompt, user_prompt
        return {
            "root_cause_summary": "Fake cause",
            "root_cause_citations": ["slack-999"],
            "ruled_out_hypotheses": [],
            "business_impact_summary": "None",
            "action_items": [],
            "milestones": [],
            "exclusion_checks": [],
            "discrepancies": [],
        }


def run_golden_evals(provider: str = "mock", model: str | None = None) -> List[EvalMetric]:
    client = create_llm_client(provider=provider, model=model)
    metrics: List[EvalMetric] = []

    with tempfile.TemporaryDirectory() as tmp:
        out_dir = Path(tmp)
        result = run_pipeline(SAMPLE_DIR, out_dir, llm_client=client)
        vp = result.viewpoint
        ev = vp.sla_evaluation
        valid_ids = set(result.ingestion.event_index.keys())

        # 1. SLA Math Accuracy (Target: 100%)
        math_checks = [
            ev.billing_month_minutes == 44640,
            ev.qualifying_downtime_minutes == 45,
            ev.degraded_non_qualifying_minutes == 10,
            ev.total_impact_minutes == 55,
            ev.achieved_uptime_pct == 99.8992,
            ev.sla_breached is True,
            ev.credit_pct_eligible == 10.0,
            ev.claim_deadline_utc == parse_utc("2027-01-07T14:55:00Z"),
        ]
        math_passed = sum(math_checks)
        metrics.append(
            EvalMetric(
                name="SLA Deterministic Math Accuracy",
                passed=all(math_checks),
                score_display=f"{math_passed}/{len(math_checks)} ({math_passed / len(math_checks) * 100:.0f}%)",
                detail="Checks month mins, 45m qualifying vs 10m degraded, 99.8992%, 10% credit, deadline",
            )
        )

        # 2. Citation Grounding Rate across all 3 rendered Markdown viewpoints (Target: 100%)
        all_cited: List[str] = []
        for key in ("engineering", "executive", "vendor_claim"):
            text = result.output_files[key].read_text(encoding="utf-8")
            all_cited.extend(CITATION_RE.findall(text))
        valid_cited = [c for c in all_cited if c in valid_ids]
        grounding_rate = (len(valid_cited) / len(all_cited) * 100.0) if all_cited else 0.0
        metrics.append(
            EvalMetric(
                name="Citation Grounding Rate (All 3 Views)",
                passed=bool(all_cited) and len(valid_cited) == len(all_cited),
                score_display=f"{len(valid_cited)}/{len(all_cited)} ({grounding_rate:.1f}%)",
                detail="Every inline [event_id] citation resolves to a real normalized event",
            )
        )

        # 3. Exclusion Classification & Red-Herring Filtering (Target: 100%)
        expected_clauses = {
            "customer_misconfiguration",
            "scheduled_maintenance",
            "single_az_deployment",
            "force_majeure",
        }
        by_clause = {c.exclusion_clause: c for c in vp.exclusion_checks}
        clause_hits = sum(
            1
            for cl in expected_clauses
            if cl in by_clause and by_clause[cl].verdict == ExclusionVerdict.RULED_OUT
        )
        metrics.append(
            EvalMetric(
                name="SLA Exclusion & Red-Herring Accuracy",
                passed=clause_hits == len(expected_clauses),
                score_display=f"{clause_hits}/{len(expected_clauses)} ({clause_hits / len(expected_clauses) * 100:.0f}%)",
                detail="All 4 SLA exclusions evaluated & v2.14.3 deploy red herring ruled out",
            )
        )

        # 4. Cross-Source Conflict Detection Recall (Target: >= 95%)
        found_topics = {d.topic for d in vp.discrepancies}
        expected_topics = {"timestamp", "root_cause"}
        topic_hits = len(found_topics & expected_topics)
        metrics.append(
            EvalMetric(
                name="Cross-Source Conflict Detection Recall",
                passed=topic_hits == len(expected_topics),
                score_display=f"{topic_hits}/{len(expected_topics)} ({topic_hits / len(expected_topics) * 100:.0f}%)",
                detail="Detected Zoom 14:15 vs Datadog 14:03 timestamp conflict + deploy root-cause conflict",
            )
        )

        # 5. Adversarial Guardrail Test: Verifier rejects fabricated event_id
        ingested = ingest_incident_directory(SAMPLE_DIR)
        contract = load_sla_contract(SAMPLE_DIR / "sla_contract.json")
        base_eval = evaluate_sla(ingested.incident_meta["incident_id"], ingested.events, contract)
        caught_hallucination = False
        try:
            extract_and_verify_viewpoint(
                ingested, contract, base_eval, _HallucinatingLLM(), max_retries=0
            )
        except CitationVerificationError:
            caught_hallucination = True
        metrics.append(
            EvalMetric(
                name="Adversarial Hallucination Rejection",
                passed=caught_hallucination,
                score_display="1/1 (100%)" if caught_hallucination else "0/1 (0%)",
                detail="Citation Verifier blocks fabricated 'slack-999' event_id",
            )
        )

    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(description="Run golden AI evaluation suite.")
    parser.add_argument("--provider", choices=["mock", "litellm", "gemini", "openai"], default="mock")
    parser.add_argument("--model", type=str, default=None)
    args = parser.parse_args()

    results = run_golden_evals(provider=args.provider, model=args.model)
    print(f"=== Golden Evaluation Scorecard (provider={args.provider}) ===")
    for m in results:
        status = "PASS" if m.passed else "FAIL"
        print(f"[{status}] {m.name}: {m.score_display} — {m.detail}")

    passed_all = all(m.passed for m in results)
    print(f"\nOverall: {'ALL CHECKS PASSED' if passed_all else 'EVALUATION FAILED'}")
    sys.exit(0 if passed_all else 1)


if __name__ == "__main__":
    main()
