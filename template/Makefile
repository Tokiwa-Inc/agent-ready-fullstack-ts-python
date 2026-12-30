SHELL := /bin/bash

UV_EXCLUDE_NEWER ?= 7 days
export UV_EXCLUDE_NEWER

E2E_BROWSERS ?= chromium

TEST_BOUND_SECONDS ?= 600

GATE_CPUS ?= $(or $(shell sh devtools/cpus.sh),$(error devtools/cpus.sh printed no CPU count. Run it to see why))

.DEFAULT_GOAL := default

.PHONY: default install hooks pre-commit gate gate-commit suite test-commit \
        test-commit-frontend test-commit-backend secrets lint lint-check test test-fast test-contract \
        test-e2e test-e2e-live db-images db-test pool-test test-contract-db db db-demo migrate roles schema \
        dev dev-frontend observe observe-test \
        dev-backend openapi \
        openapi-backend openapi-backend-check openapi-check shapes-check conformance-debt build build-e2e upgrade clean

default: install lint pre-commit

install:
	@$(MAKE) --no-print-directory hooks
	sh devtools/install.sh $(E2E_BROWSERS)

hooks:
	@sh devtools/install-hooks.sh

pre-commit:
	@sh devtools/gate.sh

gate: secrets lint-check openapi-check shapes-check test

gate-commit: secrets lint-check openapi-check shapes-check test-commit test-contract

suite: gate build

test-commit: test-commit-frontend test-commit-backend
	@echo "Commit tests passed. Slow tests, started-app tests, broader DOM tests and build did not run. CI or the release caller runs them in make suite."

test-commit-frontend:
	pnpm -C frontend test:commit --maxWorkers=$(GATE_CPUS)

test-commit-backend:
	cd backend && uv run --no-sync pytest -q --ignore=tests/started --ignore-glob='*/slow'

secrets:
	@sh devtools/secrets.sh

lint:
	pnpm -C frontend lint
	cd backend && uv run python devtools/lint.py --cpus $(GATE_CPUS)

lint-check:
	pnpm -C frontend lint:check
	cd backend && uv run python devtools/lint.py --check --cpus $(GATE_CPUS)

test: test-fast test-contract

test-fast:
	pnpm -C frontend test --maxWorkers=$(GATE_CPUS)
	cd backend && uv run pytest -q

test-contract:
	@sh devtools/contract-test.sh

test-e2e:
	pnpm -C frontend test:e2e

test-e2e-live:
	pnpm -C frontend exec playwright test --config playwright.live.config.ts

DB_TEST_IMAGE ?= postgres:17-alpine
DB_TEST_SUITE = tests/integration
POOL_TEST_IMAGE ?= edoburu/pgbouncer:v1.26.1-p0
POOL_TEST_SUITE = tests/pooling

db-images:
	docker image inspect $(DB_TEST_IMAGE) >/dev/null 2>&1 || docker pull $(DB_TEST_IMAGE)
	docker image inspect $(POOL_TEST_IMAGE) >/dev/null 2>&1 || docker pull $(POOL_TEST_IMAGE)

db-test:
ifdef TEST_DATABASE_URL
	cd backend && uv run --no-sync pytest --timeout $(TEST_BOUND_SECONDS) $(DB_TEST_SUITE)
else
	@devtools/db-test.sh $(DB_TEST_IMAGE) --timeout $(TEST_BOUND_SECONDS) $(DB_TEST_SUITE)
endif

pool-test:
ifdef TEST_PGBOUNCER_URL
	cd backend && uv run --no-sync pytest $(POOL_TEST_SUITE)
else
	@devtools/pool-test.sh $(DB_TEST_IMAGE) $(POOL_TEST_IMAGE) $(POOL_TEST_SUITE)
endif

OBSERVE_IMAGE = $(shell sed -n 's/^ *image: \(grafana\/otel-lgtm:.*\)$$/\1/p' $(COMPOSE))
OBSERVE_TEST_SUITE = tests/observe

observe-test:
	@devtools/with-container.sh observe-test OBSERVE 600 'docker exec "$$OBSERVE_CONTAINER" test -f /tmp/ready' \
		-p 127.0.0.1::3000 -p 127.0.0.1::4318 $(OBSERVE_IMAGE) -- sh -c 'cd backend && \
		OBSERVE_GRAFANA_URL=http://$$OBSERVE_ADDR_3000 OBSERVE_OTLP_URL=http://$$OBSERVE_ADDR_4318 \
		exec uv run --no-sync pytest "$$1"' sh $(OBSERVE_TEST_SUITE)

test-contract-db:
	@devtools/with-container.sh test-contract-db DB 600 'docker exec "$$DB_CONTAINER" pg_isready -h 127.0.0.1 -q' \
		-p 127.0.0.1::5432 -e POSTGRES_PASSWORD=test $(DB_TEST_IMAGE) -- devtools/contract-test-db.sh

migrate:
	cd backend && uv run --no-sync python -m app.migrate

COMPOSE = deploy/compose.yaml
DB_PORT ?= 5433
DB_SUPERUSER_PASSWORD ?= postgres
APP_DB_PASSWORD ?= app
OBSERVE_PORT ?= 3000
OTLP_PORT ?= 4318

export DB_PORT
export OBSERVE_PORT
export OTLP_PORT
export APP_DB_PASSWORD
export POSTGRES_PASSWORD = $(DB_SUPERUSER_PASSWORD)

db:
	docker compose -f $(COMPOSE) up -d --wait postgres
	@cd backend && DATABASE_OWNER_URL=postgres://postgres:$(DB_SUPERUSER_PASSWORD)@127.0.0.1:$(DB_PORT)/postgres \
		uv run --no-sync python -m app.migrate
	@echo ""
	@echo "export DATABASE_URL=postgres://app_app:$(APP_DB_PASSWORD)@127.0.0.1:$(DB_PORT)/postgres"
	@echo "# then: make dev, which starts the worker beside the backend. That role holds DML and"
	@echo "# no CREATE, so the app verifies the schema and cannot apply it -- run 'make migrate'"
	@echo "# when you add an entry."

observe:
	docker compose -f $(COMPOSE) --profile observe up -d --wait observe
	@echo ""
	@echo "export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:$(OTLP_PORT) OTEL_SERVICE_NAME=api"
	@echo "# then: make dev. Grafana is on http://127.0.0.1:$(OBSERVE_PORT) -- Explore, then Tempo"
	@echo "# for traces and Prometheus for http_server_request_duration_seconds."

db-demo:
	@cd backend && DATABASE_URL=$${DATABASE_URL:-postgres://app_app:$(APP_DB_PASSWORD)@127.0.0.1:$(DB_PORT)/postgres} \
		uv run --no-sync python devtools/isolation_demo.py

schema:
	cd backend && uv run python devtools/schema.py ../deploy/schema.sql

roles:
	cd backend && uv run python devtools/roles.py ../deploy/roles.sql

dev:
	@sh devtools/dev.sh

dev-frontend:
	pnpm -C frontend dev

dev-backend:
	cd backend && APP_ENV=development PYTHONASYNCIODEBUG=1 uv run uvicorn app.main:app --reload --port 8000

openapi-backend:
	@set -eu; status=0; \
		(cd backend && uv run python devtools/export_openapi.py ../openapi.json) & p1=$$!; \
		(cd backend && uv run python devtools/shapes.py export ../shapes.json) & p2=$$!; \
		wait $$p1 || status=1; wait $$p2 || status=1; exit $$status

openapi: openapi-backend
	pnpm -C frontend openapi:types

openapi-check: openapi
openapi-backend-check: openapi-backend

openapi-check openapi-backend-check:
	@git ls-files ':(attr:regenerate=openapi)' | grep -q . \
	  || { echo "No tracked file carries regenerate=openapi. Commit .gitattributes and the contract artifacts." >&2; exit 1; }
	@git diff --exit-code -- ':(attr:regenerate=openapi)' \
	  || { echo "" >&2; \
	       echo "The contract artifacts do not match the backend code." >&2; \
	       echo "Run 'make $(@:-check=)' and commit the result." >&2; exit 1; }

shapes-check: openapi-check
	cd backend && uv run --no-sync python devtools/shapes.py check

conformance-debt:
	pnpm -C frontend conformance --tighten

build:
	pnpm -C frontend build

build-e2e:
	VITE_CACHE_DIR=node_modules/.vite-e2e pnpm -C frontend build:e2e --base="/preview/" --outDir dist-e2e

upgrade:
	pnpm -C frontend update --latest
	cd backend && uv sync --upgrade --all-groups
	@$(MAKE) --no-print-directory openapi

clean:
	-rm -rf frontend/dist frontend/dist-e2e frontend/coverage frontend/test-results frontend/playwright-report
	-rm -rf backend/.venv backend/.pytest_cache backend/.ruff_cache
	-find backend -type d -name "__pycache__" -exec rm -rf {} +
