VENV := .venv
BIN := $(VENV)/bin
PYTHON ?= python3

.DEFAULT_GOAL := help
.PHONY: help setup setup-live test lint fmt bundle demo demo-local demo-fast demo-view demo-site eval-live clean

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

lint: ## Check lint, formatting and types (mypy --strict)
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .
	$(BIN)/mypy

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

demo: ## The six-act demo in containers (podman, else docker; CONTAINER_ENGINE overrides)
	demo/run-the-night.sh $(ARGS)

demo-local: ## The six-act demo as plain processes from .venv; ARGS="--act 5" for one act
	demo/run-the-night.sh --local $(ARGS)

demo-fast: ## demo-local with no pauses, as the tests run it (seconds)
	demo/run-the-night.sh --local --fast $(ARGS)

demo-view: ## demo-local plus the read-only live view (prints its URL; needs the paused run, not --fast)
	demo/run-the-night.sh --local --view $(ARGS)

demo-site: ## The whole demo from the browser, with buttons (this computer only); ARGS="--port N"
	$(BIN)/python -m agent.site --open $(ARGS)

setup-live: ## setup, plus the pinned SDK for live-model evaluation (the live extra)
	@if command -v uv >/dev/null 2>&1; then \
		uv venv --allow-existing $(VENV) && uv pip install --python $(BIN)/python -e ".[dev,live]"; \
	else \
		$(PYTHON) -m venv $(VENV) && $(BIN)/pip install -q --upgrade pip && $(BIN)/pip install -e ".[dev,live]"; \
	fi

eval-live: ## Live-model matrix; reads optional .env.live; ARGS="--dry-run", "--help"
	$(BIN)/python -m agent.live.eval $(if $(filter replay summarize compare,$(firstword $(ARGS))),$(ARGS),run --env-file .env.live $(ARGS))

clean: ## Remove the venv, packaging output and caches (keeps build/, the committed demo bundle)
	rm -rf $(VENV) dist *.egg-info .pytest_cache .ruff_cache .mypy_cache .coverage htmlcov
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
