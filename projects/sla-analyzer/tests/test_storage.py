"""Unit tests for Hive-style partitioned lakehouse & SQLite warehouse (Step 2)."""

import json
import tempfile
import unittest
from pathlib import Path

from sla_analyzer.db_cli import analyze_incident_from_db
from sla_analyzer.models import Audience
from sla_analyzer.storage import HiveSQLiteRepository

SAMPLE_ROOT = Path(__file__).resolve().parents[1] / "sample_data"


class TestHiveSQLiteStorage(unittest.TestCase):
    def test_hive_partitions_created_and_idempotent_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lakehouse = Path(tmp) / "lakehouse"
            repo = HiveSQLiteRepository(lakehouse)

            inc1_dir = SAMPLE_ROOT / "inc_2026_1208"
            first = repo.ingest_and_store_incident(inc1_dir)
            second = repo.ingest_and_store_incident(inc1_dir)  # idempotent reload!

            self.assertEqual(first["events_loaded"], 37)
            self.assertEqual(second["events_loaded"], 37)
            self.assertEqual(first["partitions_written"], 5)  # 5 source partitions

            # Verify actual Hive-style partition directory & JSONL format on disk
            dd_part = (
                lakehouse
                / "normalized_events"
                / "year=2026"
                / "month=12"
                / "source=datadog"
                / "incident_id=INC-2026-1208"
                / "part-000.jsonl"
            )
            self.assertTrue(dd_part.exists())
            lines = dd_part.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 16)
            self.assertEqual(json.loads(lines[0])["source_type"], "datadog")

            # Verify no duplicate rows in SQLite after second load
            events = repo.query_events("INC-2026-1208")
            self.assertEqual(len(events), 37)

    def test_db_backed_analysis_across_all_three_scenarios_and_monthly_rollup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = HiveSQLiteRepository(Path(tmp) / "lakehouse")

            for folder in sorted(SAMPLE_ROOT.iterdir()):
                if (folder / "incident_manifest.json").exists():
                    repo.ingest_and_store_incident(folder)

            # Partition-filtered list query
            dec_incidents = repo.list_incidents(year=2026, month=12)
            self.assertEqual(len(dec_incidents), 3)

            # Filtered event query (used by UI & MCP tools in Steps 3 & 5)
            zoom_events = repo.query_events("INC-2026-1208", source="zoom")
            self.assertEqual(len(zoom_events), 6)

            # Run full SLA analysis strictly FROM the DB for all 3 scenarios
            vp1, _ = analyze_incident_from_db(repo, "INC-2026-1208")
            vp2, _ = analyze_incident_from_db(repo, "INC-2026-1215")
            vp3, _ = analyze_incident_from_db(repo, "INC-2026-1222")

            self.assertEqual(vp1.sla_evaluation.credit_pct_eligible, 10.0)
            self.assertTrue(vp2.sla_evaluation.exclusions_blocking)
            self.assertEqual(vp2.sla_evaluation.credit_pct_eligible, 0.0)
            self.assertFalse(vp3.sla_evaluation.sla_breached)
            self.assertEqual(vp3.sla_evaluation.credit_pct_eligible, 0.0)

            # Verify persisted evaluation & rendered reports can be read back from DB
            saved_eval = repo.get_latest_evaluation("INC-2026-1208")
            self.assertIsNotNone(saved_eval)
            self.assertEqual(saved_eval["qualifying_downtime_minutes"], 45)
            self.assertEqual(saved_eval["credit_pct_eligible"], 10.0)

            vendor_md = repo.get_viewpoint_report("INC-2026-1208", Audience.VENDOR_CLAIM)
            self.assertIsNotNone(vendor_md)
            self.assertIn("99.8992%", vendor_md)

            # Verify monthly analytical SQL view rollup
            rollup = repo.monthly_sla_summary(2026, 12)
            self.assertEqual(len(rollup), 3)
            pg_row = [r for r in rollup if "Postgres" in r["service_name"]][0]
            self.assertEqual(pg_row["total_qualifying_minutes"], 45)
            self.assertEqual(pg_row["max_credit_pct_eligible"], 10.0)


if __name__ == "__main__":
    unittest.main()
