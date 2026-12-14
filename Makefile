PYTHON ?= python3

.PHONY: help test eval validate-k8s run-sla run-sla-all db-load db-analyze db-inspect serve-sla serve-mcp up-litellm down-litellm new-project clean

help:
	@echo "Software Factory Commands:"
	@echo "  make test                     - Run unit tests for sla-analyzer"
	@echo "  make eval                     - Run Golden AI Evaluation Scorecard (mock)"
	@echo "  make validate-k8s             - Validate all K8s manifests & LiteLLM governance guardrails"
	@echo "  make run-sla                  - Run sla-analyzer on Scenario 1 (INC-2026-1208)"
	@echo "  make run-sla-all              - Run sla-analyzer across all 3 mock scenarios"
	@echo "  make db-load                  - Load all 3 mock outages into Hive-style lakehouse DB"
	@echo "  make db-analyze               - Run SLA analysis FROM DB across all incidents + rollup"
	@echo "  make db-inspect               - Print Hive partition directory tree"
	@echo "  make serve-sla                - Start SLA Analyzer HTTP Service + Web UI + /mcp on :8000"
	@echo "  make serve-mcp                - Start standalone MCP Server (Streamable HTTP) on :8080"
	@echo "  make up-litellm               - Start LiteLLM Governance Proxy (:4000) + SLA Service (:8000) via Docker"
	@echo "  make down-litellm             - Stop LiteLLM + SLA Service Docker Compose stack"
	@echo "  make new-project NAME=my-app  - Scaffold a new project under projects/<NAME>/"
	@echo "  make clean                    - Remove generated output/, lakehouse/, and __pycache__/"

test:
	PYTHONPATH=projects/sla-analyzer/src $(PYTHON) -m unittest discover -s projects/sla-analyzer/tests -v

eval:
	PYTHONPATH=projects/sla-analyzer/src $(PYTHON) projects/sla-analyzer/evals/run_evals.py --provider mock

validate-k8s:
	$(PYTHON) scripts/validate_k8s.py

run-sla:
	PYTHONPATH=projects/sla-analyzer/src $(PYTHON) -m sla_analyzer.cli \
		--incident-dir projects/sla-analyzer/sample_data/inc_2026_1208 \
		--out-dir projects/sla-analyzer/output/inc_2026_1208

run-sla-all:
	$(MAKE) -C projects/sla-analyzer run-all

db-load:
	PYTHONPATH=projects/sla-analyzer/src $(PYTHON) -m sla_analyzer.db_cli load \
		--sample-root projects/sla-analyzer/sample_data \
		--lakehouse projects/sla-analyzer/lakehouse

db-analyze:
	PYTHONPATH=projects/sla-analyzer/src $(PYTHON) -m sla_analyzer.db_cli analyze-all \
		--lakehouse projects/sla-analyzer/lakehouse

db-inspect:
	@find projects/sla-analyzer/lakehouse -maxdepth 6 | sort

serve-sla:
	PYTHONPATH=projects/sla-analyzer/src $(PYTHON) -m sla_analyzer.server \
		--port 8000 --auto-seed

serve-mcp:
	PYTHONPATH=projects/sla-analyzer/src $(PYTHON) -m sla_analyzer.mcp_server \
		--transport http --port 8080 --auto-seed

up-litellm:
	docker compose -f platform/litellm/docker-compose.yml up --build

down-litellm:
	docker compose -f platform/litellm/docker-compose.yml down

new-project:
	@if [ -z "$(NAME)" ]; then \
		echo "Usage: make new-project NAME=billing-agent"; \
		exit 1; \
	fi
	$(PYTHON) scripts/scaffold_project.py --name "$(NAME)"

clean:
	rm -rf projects/*/output/ projects/*/lakehouse/
	find . -name "__pycache__" -type d -exec rm -rf {} +
