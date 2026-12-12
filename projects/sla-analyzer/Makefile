PYTHON ?= python3
PYTHONPATH_ENV = PYTHONPATH=src

.PHONY: help test eval run run-all run-gemini clean docker-build docker-run

help:
	@echo "Available commands:"
	@echo "  make test         - Run all unit tests"
	@echo "  make eval         - Run golden AI evaluation scorecard (mock)"
	@echo "  make run          - Run CLI on Scenario 1 (INC-2026-1208)"
	@echo "  make run-all      - Run CLI across all 3 mock scenarios"
	@echo "  make run-gemini   - Run Scenario 1 using live Gemini API (needs GEMINI_API_KEY)"
	@echo "  make clean        - Remove generated output/ and __pycache__/"
	@echo "  make docker-build - Build production container image"
	@echo "  make docker-run   - Run Scenario 1 inside Docker container"

test:
	$(PYTHONPATH_ENV) $(PYTHON) -m unittest discover -s tests -v

eval:
	$(PYTHONPATH_ENV) $(PYTHON) evals/run_evals.py --provider mock

run:
	$(PYTHONPATH_ENV) $(PYTHON) -m sla_analyzer.cli \
		--incident-dir sample_data/inc_2026_1208 \
		--out-dir output/inc_2026_1208

run-all:
	$(PYTHONPATH_ENV) $(PYTHON) -m sla_analyzer.cli \
		--incident-dir sample_data/inc_2026_1208 \
		--out-dir output/inc_2026_1208
	$(PYTHONPATH_ENV) $(PYTHON) -m sla_analyzer.cli \
		--incident-dir sample_data/inc_2026_1215_customer_exclusion \
		--out-dir output/inc_2026_1215_customer_exclusion
	$(PYTHONPATH_ENV) $(PYTHON) -m sla_analyzer.cli \
		--incident-dir sample_data/inc_2026_1222_short_non_breach \
		--out-dir output/inc_2026_1222_short_non_breach

run-gemini:
	$(PYTHONPATH_ENV) $(PYTHON) -m sla_analyzer.cli \
		--incident-dir sample_data/inc_2026_1208 \
		--out-dir output/inc_2026_1208_gemini \
		--provider gemini

clean:
	rm -rf output/
	find . -name "__pycache__" -type d -exec rm -rf {} +

docker-build:
	docker build -t sla-incident-analyzer:latest .

docker-run:
	docker run --rm \
		-v "$$(pwd)/sample_data:/app/sample_data:ro" \
		-v "$$(pwd)/output:/app/output" \
		sla-incident-analyzer:latest \
		--incident-dir /app/sample_data/inc_2026_1208 \
		--out-dir /app/output/inc_2026_1208
