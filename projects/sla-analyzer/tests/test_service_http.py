"""End-to-end HTTP routing, webhook trigger & Web UI tests (Step 3)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from sla_analyzer.server import dispatch_http_request
from sla_analyzer.service import SLAService

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_ROOT = PROJECT_ROOT / "sample_data"
UI_PATH = PROJECT_ROOT / "ui" / "index.html"


class TestHTTPServiceAndTriggers(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.service = SLAService(
            lakehouse_dir=Path(self.tmp.name) / "lakehouse",
            sample_root=SAMPLE_ROOT,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _call_json(
        self, method: str, path: str, body: Optional[Dict[str, Any]] = None
    ) -> Tuple[int, Dict[str, Any]]:
        payload = json.dumps(body).encode("utf-8") if body is not None else b""
        status, ctype, raw = dispatch_http_request(
            self.service, UI_PATH, method, path, payload
        )
        self.assertIn("application/json", ctype)
        return status, json.loads(raw.decode("utf-8"))

    def test_full_service_lifecycle_ui_api_and_webhook_trigger(self) -> None:
        # 1. Health check & Web UI HTML
        status, health = self._call_json("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["status"], "ok")

        ui_status, ui_ctype, ui_bytes = dispatch_http_request(self.service, UI_PATH, "GET", "/")
        self.assertEqual(ui_status, 200)
        self.assertIn("text/html", ui_ctype)
        self.assertIn("SLA Incident Analyzer", ui_bytes.decode("utf-8"))

        # 2. Seed sample incidents into Hive DB
        status, seeded = self._call_json("POST", "/api/seed")
        self.assertEqual(status, 200)
        self.assertEqual(seeded["loaded_count"], 3)

        # 3. List incidents & query filtered Hive events
        status, listed = self._call_json("GET", "/api/incidents?year=2026&month=12")
        self.assertEqual(status, 200)
        self.assertEqual(listed["count"], 3)

        status, zoom_ev = self._call_json("GET", "/api/incidents/INC-2026-1208/events?source=zoom")
        self.assertEqual(status, 200)
        self.assertEqual(zoom_ev["count"], 6)

        # 4. Run on-demand SLA analysis via REST POST
        status, analysis = self._call_json(
            "POST", "/api/incidents/INC-2026-1208/analyze", {"provider": "mock"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(analysis["sla_evaluation"]["qualifying_downtime_minutes"], 45)
        self.assertEqual(analysis["sla_evaluation"]["achieved_uptime_pct"], 99.8992)
        self.assertEqual(analysis["sla_evaluation"]["credit_pct_eligible"], 10.0)

        # 5. Fetch rendered Vendor SLA Claim report
        status, report = self._call_json("GET", "/api/incidents/INC-2026-1208/reports/vendor_claim")
        self.assertEqual(status, 200)
        self.assertIn("99.8992%", report["markdown"])
        self.assertIn("10.0%", report["markdown"])

        # 6. Fire simulated PagerDuty webhook trigger on Scenario 2 (customer misconfig)
        status, trigger_resp = self._call_json(
            "POST",
            "/api/triggers/webhook",
            {
                "source": "pagerduty_webhook",
                "event_type": "incident.resolved",
                "incident_id": "INC-2026-1215",
                "provider": "mock",
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(trigger_resp["analysis"]["sla_evaluation"]["exclusions_blocking"])
        self.assertEqual(trigger_resp["analysis"]["sla_evaluation"]["credit_pct_eligible"], 0.0)

        status, triggers = self._call_json("GET", "/api/triggers")
        self.assertEqual(status, 200)
        self.assertEqual(triggers["count"], 1)

        # 7. Query monthly Hive rollup
        status, rollup = self._call_json("GET", "/api/rollup/2026/12")
        self.assertEqual(status, 200)
        self.assertEqual(len(rollup["rows"]), 3)

    def test_error_status_codes(self) -> None:
        status, _ = self._call_json("GET", "/api/incidents/DOES-NOT-EXIST/events")
        self.assertEqual(status, 404)

        status, _ = self._call_json("POST", "/api/triggers/webhook", {"event_type": "incident.resolved"})
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
