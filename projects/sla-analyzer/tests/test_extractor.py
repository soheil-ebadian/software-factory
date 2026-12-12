"""Unit tests for LLM extraction, citation verification & self-correcting retries (ER-3 & ER-4)."""

import copy
import unittest
from pathlib import Path
from typing import Any, Dict, List

from sla_analyzer.extractor import (
    CitationVerificationError,
    ExtractionValidationError,
    extract_and_verify_viewpoint,
)
from sla_analyzer.ingestion import ingest_incident_directory
from sla_analyzer.llm_client import MockLLMClient
from sla_analyzer.models import ExclusionVerdict, MilestonePhase
from sla_analyzer.sla_engine import evaluate_sla, load_sla_contract

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data" / "inc_2026_1208"


class SequenceStubLLM:
    """Test double that returns a scripted sequence of JSON responses."""

    def __init__(self, responses: List[Dict[str, Any]]) -> None:
        self._responses = responses
        self.calls: List[str] = []

    def extract_incident_json(self, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
        del system_prompt
        self.calls.append(user_prompt)
        idx = min(len(self.calls) - 1, len(self._responses) - 1)
        return copy.deepcopy(self._responses[idx])


class TestExtractorAndVerifier(unittest.TestCase):
    def setUp(self) -> None:
        self.ingested = ingest_incident_directory(SAMPLE_DIR)
        self.contract = load_sla_contract(SAMPLE_DIR / "sla_contract.json")
        self.sla_eval = evaluate_sla(
            self.ingested.incident_meta["incident_id"],
            self.ingested.events,
            self.contract,
        )
        self.mock_llm = MockLLMClient()

    def _valid_payload(self) -> Dict[str, Any]:
        from sla_analyzer.llm_client import build_extraction_prompts

        sys_p, usr_p = build_extraction_prompts(
            self.ingested.incident_meta,
            self.ingested.events,
            self.contract,
            self.sla_eval,
        )
        return self.mock_llm.extract_incident_json(sys_p, usr_p)

    def test_happy_path_extraction_and_grounding(self) -> None:
        vp = extract_and_verify_viewpoint(
            self.ingested, self.contract, self.sla_eval, self.mock_llm
        )

        # All 6 lifecycle phases extracted in chronological order
        phases = [m.phase for m in vp.milestones]
        self.assertEqual(
            phases,
            [
                MilestonePhase.FIRST_SYMPTOM,
                MilestonePhase.OUTAGE_START,
                MilestonePhase.DETECTED,
                MilestonePhase.VENDOR_ACK,
                MilestonePhase.MITIGATED,
                MilestonePhase.RESOLVED,
            ],
        )

        # All 4 SLA exclusions ruled out -> credit remains 10%
        self.assertEqual(len(vp.exclusion_checks), 4)
        self.assertTrue(all(e.verdict == ExclusionVerdict.RULED_OUT for e in vp.exclusion_checks))
        self.assertFalse(vp.sla_evaluation.exclusions_blocking)
        self.assertEqual(vp.sla_evaluation.credit_pct_eligible, 10.0)

        # Timestamp + root-cause discrepancies captured
        topics = {d.topic for d in vp.discrepancies}
        self.assertIn("timestamp", topics)
        self.assertIn("root_cause", topics)

        # Every cited event_id exists in the ingested event index
        valid_ids = set(self.ingested.event_index.keys())
        for cid in vp.root_cause_citations:
            self.assertIn(cid, valid_ids)
        for ms in vp.milestones:
            self.assertTrue(set(ms.cited_event_ids).issubset(valid_ids))
        for ex in vp.exclusion_checks:
            self.assertTrue(set(ex.cited_event_ids).issubset(valid_ids))

    def test_hallucinated_citation_rejected(self) -> None:
        bad = self._valid_payload()
        bad["milestones"][0]["cited_event_ids"] = ["slack-999"]  # does not exist!
        stub = SequenceStubLLM([bad])

        with self.assertRaises(CitationVerificationError) as ctx:
            extract_and_verify_viewpoint(
                self.ingested, self.contract, self.sla_eval, stub, max_retries=0
            )
        self.assertIn("slack-999", ctx.exception.invalid_ids)

    def test_self_correcting_retry_fixes_hallucination(self) -> None:
        bad = self._valid_payload()
        bad["root_cause_citations"] = ["zoom-999"]
        good = self._valid_payload()

        stub = SequenceStubLLM([bad, good])
        vp = extract_and_verify_viewpoint(
            self.ingested, self.contract, self.sla_eval, stub, max_retries=1
        )
        self.assertEqual(len(stub.calls), 2)
        self.assertIn("zoom-999", stub.calls[1])  # error feedback passed on retry
        self.assertEqual(vp.sla_evaluation.credit_pct_eligible, 10.0)

    def test_missing_exclusion_clause_rejected(self) -> None:
        incomplete = self._valid_payload()
        incomplete["exclusion_checks"] = incomplete["exclusion_checks"][:-1]
        stub = SequenceStubLLM([incomplete])

        with self.assertRaises(ExtractionValidationError):
            extract_and_verify_viewpoint(
                self.ingested, self.contract, self.sla_eval, stub, max_retries=0
            )

    def test_low_confidence_and_applying_exclusion_block_credit_and_flag_review(self) -> None:
        payload = self._valid_payload()
        payload["exclusion_checks"][0]["verdict"] = "applies"
        payload["exclusion_checks"][0]["confidence"] = 0.65
        stub = SequenceStubLLM([payload])

        vp = extract_and_verify_viewpoint(
            self.ingested, self.contract, self.sla_eval, stub, max_retries=0
        )
        self.assertTrue(vp.sla_evaluation.exclusions_blocking)
        self.assertEqual(vp.sla_evaluation.credit_pct_eligible, 0.0)
        self.assertTrue(vp.requires_human_review)
        self.assertTrue(any("APPLIES" in r for r in vp.review_reasons))
        self.assertTrue(any("Low confidence" in r for r in vp.review_reasons))


if __name__ == "__main__":
    unittest.main()
