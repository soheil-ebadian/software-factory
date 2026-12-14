"""Unit tests for the Model Context Protocol (MCP) Server & /mcp HTTP endpoint (Step 5)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from sla_analyzer.mcp_server import MCP_PROTOCOL_VERSION, SLAMCPServer
from sla_analyzer.server import dispatch_http_request
from sla_analyzer.service import SLAService

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_ROOT = PROJECT_ROOT / "sample_data"
UI_PATH = PROJECT_ROOT / "ui" / "index.html"


class TestMCPServer(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.service = SLAService(
            lakehouse_dir=Path(self.tmp.name) / "lakehouse",
            sample_root=SAMPLE_ROOT,
        )
        self.service.seed_sample_incidents()
        self.mcp = SLAMCPServer(self.service)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_initialize_and_tools_list(self) -> None:
        init_resp = self.mcp.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertIsNotNone(init_resp)
        self.assertEqual(init_resp["result"]["protocolVersion"], MCP_PROTOCOL_VERSION)
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "sla-analyzer-mcp")

        # Notifications return None
        notif = self.mcp.handle_rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertIsNone(notif)

        list_resp = self.mcp.handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        self.assertEqual(
            tool_names,
            {
                "list_incidents",
                "query_incident_events",
                "run_sla_analysis",
                "get_viewpoint_report",
                "get_monthly_sla_rollup",
            },
        )

    def test_mcp_tool_calls_end_to_end(self) -> None:
        # 1. list_incidents
        resp = self.mcp.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "list_incidents", "arguments": {"year": 2026, "month": 12}},
            }
        )
        self.assertFalse(resp["result"]["isError"])
        listed = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(listed["count"], 3)

        # 2. query_incident_events
        resp = self.mcp.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "query_incident_events",
                    "arguments": {"incident_id": "INC-2026-1208", "source": "datadog"},
                },
            }
        )
        self.assertFalse(resp["result"]["isError"])
        events = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(events["count"], 16)

        # 3. run_sla_analysis
        resp = self.mcp.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "run_sla_analysis",
                    "arguments": {"incident_id": "INC-2026-1208", "provider": "mock"},
                },
            }
        )
        self.assertFalse(resp["result"]["isError"])
        analysis = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(analysis["sla_evaluation"]["credit_pct_eligible"], 10.0)

        # 4. get_viewpoint_report
        resp = self.mcp.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {
                    "name": "get_viewpoint_report",
                    "arguments": {"incident_id": "INC-2026-1208", "audience": "vendor_claim"},
                },
            }
        )
        self.assertFalse(resp["result"]["isError"])
        self.assertIn("99.8992%", resp["result"]["content"][0]["text"])

        # 5. get_monthly_sla_rollup
        resp = self.mcp.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 14,
                "method": "tools/call",
                "params": {"name": "get_monthly_sla_rollup", "arguments": {"year": 2026, "month": 12}},
            }
        )
        self.assertFalse(resp["result"]["isError"])
        rollup = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(len(rollup["rows"]), 3)

    def test_streamable_http_mcp_endpoint_and_errors(self) -> None:
        req_body = json.dumps({"jsonrpc": "2.0", "id": 99, "method": "tools/list"}).encode("utf-8")
        status, _, raw = dispatch_http_request(self.service, UI_PATH, "POST", "/mcp", req_body)
        self.assertEqual(status, 200)
        parsed = json.loads(raw.decode("utf-8"))
        self.assertEqual(len(parsed["result"]["tools"]), 5)

        unknown_method = self.mcp.handle_rpc({"jsonrpc": "2.0", "id": 100, "method": "unknown/op"})
        self.assertEqual(unknown_method["error"]["code"], -32601)

        unknown_tool = self.mcp.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 101,
                "method": "tools/call",
                "params": {"name": "nonexistent_tool", "arguments": {}},
            }
        )
        self.assertTrue(unknown_tool["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
