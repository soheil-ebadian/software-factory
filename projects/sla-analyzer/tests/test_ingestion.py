"""Unit tests for multi-source ingestion & UTC normalization (ER-1)."""

import json
import tempfile
import unittest
from pathlib import Path

from sla_analyzer.ingestion import ingest_incident_directory, parse_zoom_vtt
from sla_analyzer.models import SourceType, TrustTier, parse_utc

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data" / "inc_2026_1208"


class TestIngestion(unittest.TestCase):
    def test_ingest_full_synthetic_incident(self) -> None:
        result = ingest_incident_directory(SAMPLE_DIR)

        self.assertEqual(result.incident_meta["incident_id"], "INC-2026-1208")
        self.assertEqual(len(result.artifacts), 5)
        self.assertEqual(result.warnings, [])

        # Every raw artifact must carry a valid 64-char SHA-256 hex digest
        for artifact in result.artifacts:
            self.assertEqual(len(artifact.sha256_hash), 64)

        # Verify all 5 source types are represented with expected counts
        by_source = {}
        for event in result.events:
            by_source.setdefault(event.source_type, []).append(event)

        self.assertEqual(len(by_source[SourceType.DATADOG]), 16)   # 13 buckets + 3 monitor alerts
        self.assertEqual(len(by_source[SourceType.PAGERDUTY]), 4)
        self.assertEqual(len(by_source[SourceType.SLACK]), 8)
        self.assertEqual(len(by_source[SourceType.ZOOM]), 6)
        self.assertEqual(len(by_source[SourceType.GDOC]), 3)

        # Verify Trust Tiers assigned accurately
        self.assertTrue(all(e.trust_tier == TrustTier.TELEMETRY for e in by_source[SourceType.DATADOG]))
        self.assertTrue(all(e.trust_tier == TrustTier.TELEMETRY for e in by_source[SourceType.PAGERDUTY]))
        self.assertTrue(all(e.trust_tier == TrustTier.DOCS for e in by_source[SourceType.GDOC]))
        self.assertTrue(all(e.trust_tier == TrustTier.CHATTER for e in by_source[SourceType.SLACK]))
        self.assertTrue(all(e.trust_tier == TrustTier.CHATTER for e in by_source[SourceType.ZOOM]))

        # Verify global deterministic sort order
        timestamps = [e.timestamp_utc for e in result.events]
        self.assertEqual(timestamps, sorted(timestamps))

    def test_zoom_relative_offset_anchored_to_utc(self) -> None:
        result = ingest_incident_directory(SAMPLE_DIR)
        # Cue #2 in zoom_transcript.vtt is 00:06:30.000 anchored at 2026-12-08T14:12:00Z -> 14:18:30Z
        zoom_2 = result.event_index["zoom-002"]
        self.assertEqual(zoom_2.timestamp_utc, parse_utc("2026-12-08T14:18:30Z"))
        self.assertEqual(zoom_2.author, "Devon Park")
        self.assertIn("14:15 UTC", zoom_2.content)

    def test_zoom_missing_anchor_raises_value_error(self) -> None:
        vtt_path = SAMPLE_DIR / "zoom_transcript.vtt"
        with self.assertRaises(ValueError):
            parse_zoom_vtt(
                vtt_path,
                incident_id="INC-2026-1208",
                artifact_id="art-zoom",
                meeting_start_utc=None,
            )

    def test_slack_epoch_conversion(self) -> None:
        result = ingest_incident_directory(SAMPLE_DIR)
        slack_1 = result.event_index["slack-001"]
        self.assertEqual(slack_1.timestamp_utc, parse_utc("2026-12-08T14:09:10Z"))
        self.assertEqual(slack_1.author, "Maya Chen")

    def test_partial_source_ingestion_warns_instead_of_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # Copy only datadog.json + manifest pointing to a missing zoom file
            (tmp_dir / "datadog.json").write_text(
                (SAMPLE_DIR / "datadog.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            manifest = {
                "incident_id": "INC-PARTIAL",
                "title": "Partial Test",
                "sources": {
                    "datadog": {"file": "datadog.json"},
                    "zoom": {"file": "missing.vtt", "meeting_start_utc": "2026-12-08T14:12:00Z"},
                },
            }
            (tmp_dir / "incident_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

            result = ingest_incident_directory(tmp_dir)
            self.assertEqual(len(result.artifacts), 1)
            self.assertGreaterEqual(len(result.warnings), 1)
            self.assertTrue(any("zoom" in w for w in result.warnings))


if __name__ == "__main__":
    unittest.main()
