"""End-to-end tests for multi-audience rendering & CLI pipeline (ER-5)."""

import json
import re
import tempfile
import unittest
from pathlib import Path

from sla_analyzer.cli import run_pipeline

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data" / "inc_2026_1208"
CITATION_RE = re.compile(r"`\[([a-z]+-\d+)\]`")


class TestRendererAndCLI(unittest.TestCase):
    def test_end_to_end_pipeline_consistency_and_citation_grounding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "reports"
            result = run_pipeline(SAMPLE_DIR, out_dir)

            # All 4 expected files created
            expected_files = [
                "engineering_postmortem.md",
                "executive_brief.md",
                "vendor_sla_claim.md",
                "canonical_viewpoint.json",
            ]
            for fname in expected_files:
                self.assertTrue((out_dir / fname).exists(), f"Missing {fname}")

            eng_md = (out_dir / "engineering_postmortem.md").read_text(encoding="utf-8")
            exec_md = (out_dir / "executive_brief.md").read_text(encoding="utf-8")
            vendor_md = (out_dir / "vendor_sla_claim.md").read_text(encoding="utf-8")

            # 1. Cross-audience numeric consistency (Single Canonical IR guarantee)
            for label, md in [("eng", eng_md), ("exec", exec_md), ("vendor", vendor_md)]:
                self.assertIn("99.8992%", md, f"{label} missing achieved uptime %")
                self.assertIn("10.0%", md, f"{label} missing credit %")
                self.assertIn("45", md, f"{label} missing qualifying downtime mins")

            # 2. Audience-specific content checks
            self.assertIn("MTTD", eng_md)
            self.assertIn("Ruled-Out Hypotheses", eng_md)
            self.assertIn("18,000 failed checkout attempts", exec_md)
            self.assertIn("Qualifying Downtime Intervals", vendor_md)
            self.assertIn("SHA-256 Digest", vendor_md)

            # 3. 100% citation grounding check across all 3 rendered Markdown files
            valid_ids = set(result.ingestion.event_index.keys())
            for label, md in [("eng", eng_md), ("exec", exec_md), ("vendor", vendor_md)]:
                cited_in_doc = set(CITATION_RE.findall(md))
                self.assertGreater(len(cited_in_doc), 0, f"{label} has no citations")
                unknown = cited_in_doc - valid_ids
                self.assertEqual(unknown, set(), f"{label} contains ungrounded citations: {unknown}")

            # 4. Canonical JSON parses cleanly and matches SLAEvaluation
            canonical = json.loads((out_dir / "canonical_viewpoint.json").read_text(encoding="utf-8"))
            self.assertEqual(canonical["sla_evaluation"]["qualifying_downtime_minutes"], 45)
            self.assertEqual(canonical["sla_evaluation"]["credit_pct_eligible"], 10.0)


if __name__ == "__main__":
    unittest.main()
