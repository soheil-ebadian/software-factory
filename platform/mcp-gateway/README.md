# Shared MCP Gateway & Tool Registry (`platform/mcp-gateway/`)

Exposes backend services built on `software-factory` as standardized **Model Context Protocol (MCP)** tools so any AI assistant (Antigravity, Claude Desktop, Cursor, or an autonomous SRE agent) can query databases and trigger workflows safely.

## Registered Servers
See `registry.json` — starting with **`sla-analyzer`**, which exposes 5 typed tools:
1. `list_incidents`
2. `query_incident_events`
3. `run_sla_analysis`
4. `get_viewpoint_report`
5. `get_monthly_sla_rollup`

## Quick Test Over Streamable HTTP (`POST /mcp`)
While `make serve-sla` is running on port `8000`:
```bash
# 1. Discover available MCP tools
curl -s http://localhost:8000/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python3 -m json.tool

# 2. Invoke run_sla_analysis via MCP
curl -s http://localhost:8000/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"run_sla_analysis","arguments":{"incident_id":"INC-2026-1208","provider":"mock"}}}' | python3 -m json.tool
```

## Connect Locally via `stdio` (AI IDE)
Copy `mcp_client_config.example.json` into your IDE's MCP settings and update `PYTHONPATH` to your local clone of `software-factory/projects/sla-analyzer/src`.
