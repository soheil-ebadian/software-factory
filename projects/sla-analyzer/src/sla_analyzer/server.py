"""Zero-dependency HTTP Service & Web UI server for sla-analyzer (Step 3).

Separates pure HTTP routing (`dispatch_http_request`) from socket serving
(`create_http_server`) so all routes, JSON responses, and status codes are
fast and deterministic to test without binding TCP ports, while still serving
live HTTP traffic on port 8000 in Cloud Shell, Docker, and Kubernetes.
"""

from __future__ import annotations

import argparse
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from sla_analyzer.mcp_server import SLAMCPServer
from sla_analyzer.service import SLAService


def _json_response(status: int, payload: Dict[str, Any]) -> Tuple[int, str, bytes]:
    return (
        int(status),
        "application/json; charset=utf-8",
        json.dumps(payload, indent=2).encode("utf-8"),
    )


def _html_response(status: int, html: str) -> Tuple[int, str, bytes]:
    return (int(status), "text/html; charset=utf-8", html.encode("utf-8"))


def _parse_optional_int(qs: Dict[str, list], key: str) -> Optional[int]:
    vals = qs.get(key)
    if not vals or not vals[0]:
        return None
    return int(vals[0])


def dispatch_http_request(
    service: SLAService,
    ui_path: Path,
    method: str,
    raw_path: str,
    body_bytes: bytes = b"",
) -> Tuple[int, str, bytes]:
    """Pure HTTP router returning (status_code, content_type, body_bytes)."""
    parsed = urlparse(raw_path)
    path = parsed.path.rstrip("/") or "/"
    qs = parse_qs(parsed.query)
    parts = [p for p in path.split("/") if p]
    verb = method.upper()

    try:
        if verb == "GET":
            if path == "/":
                if ui_path.exists():
                    return _html_response(HTTPStatus.OK, ui_path.read_text(encoding="utf-8"))
                return _html_response(HTTPStatus.OK, "<h1>SLA Analyzer API Running</h1>")

            if path == "/health":
                return _json_response(HTTPStatus.OK, service.health())

            if path == "/api/incidents":
                return _json_response(
                    HTTPStatus.OK,
                    service.list_incidents(
                        year=_parse_optional_int(qs, "year"),
                        month=_parse_optional_int(qs, "month"),
                        vendor=qs.get("vendor", [None])[0],
                    ),
                )

            if path == "/api/triggers":
                return _json_response(HTTPStatus.OK, service.list_triggers())

            # GET /api/incidents/<id>/events
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "incidents" and parts[3] == "events":
                return _json_response(
                    HTTPStatus.OK,
                    service.get_incident_events(
                        incident_id=parts[2],
                        source=qs.get("source", [None])[0],
                        trust_tier=_parse_optional_int(qs, "trust_tier"),
                    ),
                )

            # GET /api/incidents/<id>/reports/<audience>
            if len(parts) == 5 and parts[0] == "api" and parts[1] == "incidents" and parts[3] == "reports":
                return _json_response(
                    HTTPStatus.OK,
                    service.get_report(incident_id=parts[2], audience_str=parts[4]),
                )

            # GET /api/rollup/<year>/<month>
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "rollup":
                return _json_response(
                    HTTPStatus.OK,
                    service.monthly_rollup(year=int(parts[2]), month=int(parts[3])),
                )

            return _json_response(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: GET {path}"})

        if verb == "POST":
            raw_text = body_bytes.decode("utf-8").strip() if body_bytes else ""
            body = json.loads(raw_text) if raw_text else {}

            if path == "/api/seed":
                return _json_response(HTTPStatus.OK, service.seed_sample_incidents())

            # POST /api/incidents/<id>/analyze
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "incidents" and parts[3] == "analyze":
                return _json_response(
                    HTTPStatus.OK,
                    service.analyze_incident(
                        incident_id=parts[2],
                        provider=str(body.get("provider", "mock")),
                        model=body.get("model"),
                    ),
                )

            # POST /api/triggers/webhook
            if path == "/api/triggers/webhook":
                return _json_response(HTTPStatus.OK, service.handle_webhook_trigger(body))

            # POST /mcp — Streamable HTTP Model Context Protocol endpoint
            if path == "/mcp":
                mcp_resp = SLAMCPServer(service).handle_rpc(body)
                if mcp_resp is None:
                    return (int(HTTPStatus.NO_CONTENT), "application/json; charset=utf-8", b"")
                return _json_response(HTTPStatus.OK, mcp_resp)

            return _json_response(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: POST {path}"})

        return _json_response(HTTPStatus.METHOD_NOT_ALLOWED, {"error": f"Method not allowed: {verb}"})
    except KeyError as exc:
        return _json_response(HTTPStatus.NOT_FOUND, {"error": str(exc)})
    except (ValueError, json.JSONDecodeError) as exc:
        return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
    except Exception as exc:
        return _json_response(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})


def create_http_server(
    service: SLAService,
    ui_path: Path,
    host: str = "0.0.0.0",
    port: int = 8000,
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer bound to SLAService & Web UI."""

    class SLAHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            if os.environ.get("SLA_QUIET_LOGS") == "1":
                return
            super().log_message(format, *args)

        def _handle(self, method: str) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body_bytes = self.rfile.read(length) if length > 0 else b""
            status, content_type, resp_bytes = dispatch_http_request(
                service=service,
                ui_path=ui_path,
                method=method,
                raw_path=self.path,
                body_bytes=body_bytes,
            )
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

    return ThreadingHTTPServer((host, port), SLAHandler)


def _default_paths() -> Tuple[Path, Path, Path]:
    project_root = Path(__file__).resolve().parents[2]
    return (
        project_root / "lakehouse",
        project_root / "sample_data",
        project_root / "ui" / "index.html",
    )


def main() -> None:
    default_lakehouse, default_samples, default_ui = _default_paths()

    parser = argparse.ArgumentParser(description="Run the SLA Analyzer HTTP Service & Web UI.")
    parser.add_argument("--host", default=os.environ.get("SLA_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SLA_PORT", "8000")))
    parser.add_argument(
        "--lakehouse",
        type=Path,
        default=Path(os.environ.get("SLA_LAKEHOUSE_DIR", str(default_lakehouse))),
    )
    parser.add_argument("--sample-root", type=Path, default=default_samples)
    parser.add_argument("--auto-seed", action="store_true", help="Load sample incidents on startup if DB is empty.")
    args = parser.parse_args()

    service = SLAService(lakehouse_dir=args.lakehouse, sample_root=args.sample_root)
    if args.auto_seed and not service.repo.list_incidents() and args.sample_root.exists():
        seeded = service.seed_sample_incidents()
        print(f"Auto-seeded {seeded['loaded_count']} incidents into {args.lakehouse}")

    httpd = create_http_server(service=service, ui_path=default_ui, host=args.host, port=args.port)
    print(f"SLA Analyzer Service listening on http://{args.host}:{args.port}")
    print(f"  - Web UI:    http://localhost:{args.port}/")
    print(f"  - Health:    http://localhost:{args.port}/health")
    print(f"  - Lakehouse: {args.lakehouse}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down SLA Analyzer Service...")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
