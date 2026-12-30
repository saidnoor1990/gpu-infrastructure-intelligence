SIM := services/telemetry-simulator
ENG := services/diagnostic-engine
PY  := $(SIM)/.venv/bin
.PHONY: help setup up down status logs validate diagnose dev test lint rules

help: ; @grep -E '^[a-z-]+:[^#]*## [A-Z]' $(MAKEFILE_LIST) | sed 's/:.*## /\t/' | expand -t 12

setup: ## Create .env with random secrets
	@python3 scripts/setup_env.py
up: setup ## Build and start the stack, wait until healthy
	docker compose up -d --build --wait
down: ## Stop the stack, keep stored data
	docker compose down
status: ## Show container health
	docker compose ps
logs: ## Follow simulator logs
	docker compose logs -f telemetry-simulator
validate: ## End-to-end check of the running stack (about 5 minutes)
	python3 scripts/validate_phase1.py
diagnose: ## Explain active faults from the metrics
	python3 scripts/diagnose.py
dev: ## Create the Python development environment
	python3 -m venv $(SIM)/.venv && $(PY)/pip install -q -e '$(SIM)[dev]' -e '$(ENG)[dev]'
test: ## Unit and integration tests
	cd $(SIM) && .venv/bin/pytest --cov=gii_simulator
	cd $(ENG) && ../telemetry-simulator/.venv/bin/pytest --cov=gii_diagnostics
lint: ## Lint, format check, types, generated files
	cd $(SIM) && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
	cd $(ENG) && V=../telemetry-simulator/.venv/bin && $$V/ruff check . && $$V/ruff format --check . && $$V/mypy
	python3 scripts/build_dashboards.py --check
rules: ## Check and unit-test Prometheus rules
	docker compose run --rm --no-deps --entrypoint promtool prometheus check config /etc/prometheus/prometheus.yml
	docker compose run --rm --no-deps --entrypoint promtool -v ./observability/prometheus:/work:ro prometheus test rules /work/tests/gpu-fleet.test.yml /work/tests/diagnostics.test.yml
