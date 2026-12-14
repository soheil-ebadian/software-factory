"""Spec-compliant Model Context Protocol (MCP) Server for sla-analyzer (Step 5).

Implements JSON-RPC 2.0 MCP methods (`initialize`, `notifications/initialized`,
`ping`, `tools/list`, `tools/call`) with zero external dependencies, delegating
directly to `SLAService` so business logic is never duplicated.

Supports TWO transports:
  1. `stdio` — for local AI IDEs (Antigravity, Claude Desktop, Cursor)
  2. `http`  — Streamable HTTP (`POST /mcp`) for Kubernetes & LiteLLM MCP Gateway

Run locally:
  PYTHONPATH=projects/sla-analyzer/src python3 -m sla_analyzer.mcp_server --transport stdio
  PYTHONPATH=projects/sla-analyzer/src python3 -m sla_analyzer.mcp_server --transport http --port 8080
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

from sla_analyzer.service import SLAService

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {
    "name": "sla-analyzer-mcp",
    "version": "0.1.0",
}

MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "list_incidents",
        "description": (
            "List cloud incidents stored in the Hive-style analytical warehouse, "
            "optionally filtered by year, month, or cloud vendor."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "year": {"type": "integer", "description": "Optional partition year (e.g., 2026)"},
                "month": {"type": "integer", "description": "Optional partition month (1-12)"},
                "vendor": {"type": "string", "description": "Optional vendor filter (e.g., CloudVendorX)"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "query_incident_events",
        "description": (
            "Query normalized UTC timeline events for an incident from the Hive warehouse, "
            "optionally filtered by source (datadog, pagerduty, slack, zoom, gdoc) or trust_tier (1, 2, 3)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "string", "description": "Incident ID (e.g., INC-2026-1208)"},
                "source": {
                    "type": "string",
                    "enum": ["datadog", "pagerduty", "slack", "zoom", "gdoc"],
                },
                "trust_tier": {"type": "integer", "enum": [1, 2, 3]},
            },
            "required": ["incident_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_sla_analysis",
        "description": (
            "Execute deterministic SLA math + citation-verified AI extraction + SLA exclusion checks "
            "for an incident stored in the Hive warehouse and persist the results."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "string", "description": "Incident ID to analyze"},
                "provider": {
                    "type": "string",
                    "enum": ["mock", "litellm", "gemini", "openai"],
                    "default": "mock",
                },
                "model": {"type": "string", "description": "Optional LiteLLM alias or model override"},
            },
            "required": ["incident_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_viewpoint_report",
        "description": (
            "Retrieve a rendered, citation-backed Markdown viewpoint report from the warehouse "
            "for one of the three audiences: engineering, executive, or vendor_claim."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "string"},
                "audience": {
                    "type": "string",
                    "enum": ["engineering", "executive", "vendor_claim"],
                },
            },
            "required": ["incident_id", "audience"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_monthly_sla_rollup",
        "description": (
            "Query the Hive SQL analytical view (v_monthly_sla_rollup) aggregating qualifying "
            "downtime minutes and credit eligibility across all incidents in a calendar month."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "year": {"type": "integer", "description": "Billing year (e.g., 2026)"},
                "month": {"type": "integer", "description": "Billing month (1-12)"},
            },
            "required": ["year", "month"],
            "additionalProperties": False,
        },
    },
]


class SLAMCPServer:
    """JSON-RPC 2.0 MCP protocol dispatcher backed by SLAService."""

    def __init__(self, service: SLAService) -> None:
        self.service = service

    def _call_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        try:
            if name == "list_incidents":
                data = self.service.list_incidents(
                    year=args.get("year"),
                    month=args.get("month"),
                    vendor=args.get("vendor"),
                )
            elif name == "query_incident_events":
                data = self.service.get_incident_events(
                    incident_id=str(args["incident_id"]),
                    source=args.get("source"),
                    trust_tier=args.get("trust_tier"),
                )
            elif name == "run_sla_analysis":
                data = self.service.analyze_incident(
                    incident_id=str(args["incident_id"]),
                    provider=str(args.get("provider", "mock")),
                    model=args.get("model"),
                )
            elif name == "get_viewpoint_report":
                data = self.service.get_report(
                    incident_id=str(args["incident_id"]),
                    audience_str=str(args["audience"]),
                )
                return {
                    "content": [{"type": "text", "text": data["markdown"]}],
                    "isError": False,
                }
            elif name == "get_monthly_sla_rollup":
                data = self.service.monthly_rollup(
                    year=int(args["year"]),
                    month=int(args["month"]),
                )
            else:
                return {
                    "content": [{"type": "text", "text": f"Unknown tool: '{name}'"}],
                    "isError": True,
                }

            return {
                "content": [{"type": "text", "text": json.dumps(data, indent=2)}],
                "isError": False,
            }
        except Exception as exc:
            return {
                "content": [{"type": "text", "text": f"Tool execution error: {exc}"}],
                "isError": True,
            }

    def handle_rpc(self, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Process a single JSON-RPC 2.0 MCP message; returns None for notifications."""
        req_id = request.get("id")
        method = request.get("method", "")
        params = request.get("params") or {}

        # Notifications have no 'id' and expect no response
        if method.startswith("notifications/"):
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": SERVER_INFO,
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": MCP_TOOLS},
            }

        if method == "tools/call":
            tool_name = params.get("name")
            if not tool_name:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "Missing required param 'name'"},
                }
            tool_args = params.get("arguments") or {}
            result = self._call_tool(str(tool_name), dict(tool_args))
            return {"jsonrpc": "2.0", "id": req_id, "result": result}

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def run_stdio_loop(mcp: SLAMCPServer) -> None:
    """Line-delimited JSON-RPC stdio transport for local AI IDE MCP clients."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue

        response = mcp.handle_rpc(request)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()


def run_http_server(mcp: SLAMCPServer, host: str = "0.0.0.0", port: int = 8080) -> None:
    """Standalone Streamable HTTP MCP transport (`POST /mcp` + `GET /health`)."""

    class MCPHTTPHandler(BaseHTTPRequestHandler):
        def _send(self, status: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path.rstrip("/") == "/health":
                self._send(HTTPStatus.OK, {"status": "ok", "server": SERVER_INFO})
                return
            self._send(HTTPStatus.NOT_FOUND, {"error": "Use POST /mcp for MCP JSON-RPC calls"})

        def do_POST(self) -> None:
            if self.path.rstrip("/") != "/mcp":
                self._send(HTTPStatus.NOT_FOUND, {"error": "Endpoint is POST /mcp"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            response = mcp.handle_rpc(json.loads(raw))
            if response is None:
                self.send_response(HTTPStatus.NO_CONTENT)
                self.end_headers()
                return
            self._send(HTTPStatus.OK, response)

    httpd = ThreadingHTTPServer((host, port), MCPHTTPHandler)
    print(f"SLA Analyzer MCP Server (Streamable HTTP) listening on http://{host}:{port}/mcp")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main() -> None:
    project_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Run the SLA Analyzer MCP Server.")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default=os.environ.get("MCP_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MCP_PORT", "8080")))
    parser.add_argument(
        "--lakehouse",
        type=Path,
        default=Path(os.environ.get("SLA_LAKEHOUSE_DIR", str(project_root / "lakehouse"))),
    )
    parser.add_argument("--sample-root", type=Path, default=project_root / "sample_data")
    parser.add_argument("--auto-seed", action="store_true")
    args = parser.parse_args()

    service = SLAService(lakehouse_dir=args.lakehouse, sample_root=args.sample_root)
    if args.auto_seed and not service.repo.list_incidents() and args.sample_root.exists():
        service.seed_sample_incidents()

    mcp = SLAMCPServer(service)
    if args.transport == "stdio":
        run_stdio_loop(mcp)
    else:
        run_http_server(mcp, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
