VENV := .venv
BIN := $(VENV)/bin
PYTHON ?= python3

.DEFAULT_GOAL := help
.PHONY: help setup test lint fmt bundle demo demo-local clean

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-11s %s\n", $$1, $$2}'

setup: ## Create .venv and install the project with dev extras
	@if command -v uv >/dev/null 2>&1; then \
		uv venv --allow-existing $(VENV) && uv pip install --python $(BIN)/python -e ".[dev]"; \
	else \
		$(PYTHON) -m venv $(VENV) && $(BIN)/pip install -q --upgrade pip && $(BIN)/pip install -e ".[dev]"; \
	fi

test: ## Run the test suite
	$(BIN)/pytest

lint: ## Check lint and formatting
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

fmt: ## Apply lint fixes and formatting
	$(BIN)/ruff check --fix .
	$(BIN)/ruff format .

bundle: ## Compile the runbook, test the bundle, print its pin and TOOL_ALLOWLIST
	$(BIN)/clausewall compile
	$(BIN)/clausewall test-bundle build/demo-bundle | tail -n 1
	@pin=$$($(BIN)/python -c 'import json; from clausewall.canonical import sha256_json; \
		print(sha256_json(json.load(open("build/demo-bundle/manifest.json"))))'); \
	echo "CLAUSEWALL_BUNDLE_SHA256=$$pin"; \
	echo "TOOL_ALLOWLIST=$$($(BIN)/clausewall bundle allowlist build/demo-bundle --sha256 $$pin)"

demo: ## The night in containers (podman, else docker; CONTAINER_ENGINE overrides)
	demo/run-the-night.sh

demo-local: ## The night as plain processes from .venv, no container runtime
	demo/run-the-night.sh --local

clean: ## Remove the venv, build output and caches
	rm -rf $(VENV) dist *.egg-info .pytest_cache .ruff_cache .coverage htmlcov
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
