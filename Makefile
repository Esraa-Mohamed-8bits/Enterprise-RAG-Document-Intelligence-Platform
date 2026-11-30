.PHONY: help venv install lint typecheck test test-integration check up down logs

VENV ?= .venv
PY := $(abspath $(VENV))/bin/python
BIN := $(abspath $(VENV))/bin

help:  ## Show targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "%-18s %s\n", $$1, $$2}'

venv:  ## Create the virtualenv
	python3 -m venv $(VENV)

install: venv  ## Install backend + dev dependencies
	$(PY) -m pip install -e "backend[dev]"

lint:  ## Ruff lint + format check
	cd backend && $(BIN)/ruff check . && $(BIN)/ruff format --check .

typecheck:  ## mypy (strict)
	cd backend && $(BIN)/mypy app tests

test:  ## Unit tests (integration tests skip unless enabled)
	cd backend && $(PY) -m pytest -q

test-integration:  ## Integration tests (needs NEXA_DATABASE_URL / NEXA_REDIS_URL / NEXA_JWT_SECRET)
	cd backend && NEXA_RUN_INTEGRATION=1 $(PY) -m pytest -q -m integration

check: lint typecheck test  ## Everything CI runs, locally

up:  ## Start the local stack (requires .env)
	docker compose up -d --build

down:  ## Stop the local stack
	docker compose down

logs:  ## Tail API logs
	docker compose logs -f api
