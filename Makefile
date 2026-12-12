PYTHON ?= python3

.PHONY: help test eval run-sla run-sla-all new-project clean

help:
	@echo "Software Factory Commands:"
	@echo "  make test                     - Run unit tests for sla-analyzer"
	@echo "  make eval                     - Run Golden AI Evaluation Scorecard (mock)"
	@echo "  make run-sla                  - Run sla-analyzer on Scenario 1 (INC-2026-1208)"
	@echo "  make run-sla-all              - Run sla-analyzer across all 3 mock scenarios"
	@echo "  make new-project NAME=my-app  - Scaffold a new project under projects/<NAME>/"
	@echo "  make clean                    - Remove generated output/ and __pycache__/"

test:
	PYTHONPATH=projects/sla-analyzer/src $(PYTHON) -m unittest discover -s projects/sla-analyzer/tests -v

eval:
	PYTHONPATH=projects/sla-analyzer/src $(PYTHON) projects/sla-analyzer/evals/run_evals.py --provider mock

run-sla:
	PYTHONPATH=projects/sla-analyzer/src $(PYTHON) -m sla_analyzer.cli \
		--incident-dir projects/sla-analyzer/sample_data/inc_2026_1208 \
		--out-dir projects/sla-analyzer/output/inc_2026_1208

run-sla-all:
	$(MAKE) -C projects/sla-analyzer run-all

new-project:
	@if [ -z "$(NAME)" ]; then \
		echo "Usage: make new-project NAME=billing-agent"; \
		exit 1; \
	fi
	$(PYTHON) scripts/scaffold_project.py --name "$(NAME)"

clean:
	rm -rf projects/*/output/ projects/*/lakehouse/
	find . -name "__pycache__" -type d -exec rm -rf {} +
