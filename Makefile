.DEFAULT_GOAL := help

.PHONY: help infra-up infra-down infra-logs infra-reset \
        install install-hooks migrate migrate-new migrate-down \
        api-dev runner-dev desktop-dev sandbox-image \
        lint lint-fix typecheck test test-cov evals \
        clean

# ── Help ─────────────────────────────────────────────────────────────────────
help: ## Show this help message
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	  | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-22s\033[0m %s\n", $$1, $$2}'

# ── Infra ────────────────────────────────────────────────────────────────────
# The repo-root .env (when present) feeds compose's ${...} values, e.g. the
# OpenObserve root user from OPENOBSERVE_EMAIL / OPENOBSERVE_PASSWORD.
COMPOSE := docker compose -f infra/docker-compose.yml $(if $(wildcard .env),--env-file .env)

infra-up: ## Start Postgres+pgvector, Redis, OpenObserve (detached)
	$(COMPOSE) up -d --wait

infra-down: ## Stop infra containers (keep volumes)
	$(COMPOSE) down

infra-logs: ## Tail all infra container logs
	$(COMPOSE) logs -f

infra-reset: ## ⚠ Destroy infra containers AND volumes (data loss)
	$(COMPOSE) down -v

# ── Install ───────────────────────────────────────────────────────────────────
install: ## Install all Python workspace deps (uv) + desktop npm deps
	uv sync --all-packages
	cd apps/desktop && npm install

install-hooks: ## Install pre-commit hooks
	uv run pre-commit install

# ── Database migrations ───────────────────────────────────────────────────────
migrate: ## Run Alembic migrations to head
	cd packages/store && uv run alembic upgrade head

migrate-new: ## Generate a new migration  (usage: make migrate-new MSG="add sessions")
	cd packages/store && uv run alembic revision --autogenerate -m "$(MSG)"

migrate-down: ## Downgrade one migration step
	cd packages/store && uv run alembic downgrade -1

# ── Dev servers ───────────────────────────────────────────────────────────────
api-dev: ## Run FastAPI dev server with hot-reload (port 8000)
	cd apps/api && uv run uvicorn api.main:app --reload --port 8000

runner-dev: ## Run a runner (claims queued agent and indexing runs). Start more for more capacity.
	cd apps/runner && uv run python -m runner

desktop-dev: ## Run Electron + Vite dev (hot-reload)
	cd apps/desktop && npm run dev

sandbox-image: ## Build the per-session sandbox image (needed with SANDBOX_PROVIDER=docker)
	docker build -f infra/docker/sandbox.Dockerfile -t agentharness-sandbox:latest .

# ── Quality ────────────────────────────────────────────────────────────────────
lint: ## Run ruff check + format-check + eslint
	uv run ruff check .
	uv run ruff format --check .
	cd apps/desktop && npm run lint

lint-fix: ## Auto-fix Python + JS/TS lint issues
	uv run ruff check --fix .
	uv run ruff format .

typecheck: ## Run mypy (Python) + tsc (TypeScript)
	uv run mypy apps/*/src packages/*/src
	cd apps/desktop && npm run typecheck

test: ## Run pytest
	uv run pytest

test-cov: ## Run pytest with coverage report
	uv run pytest --cov --cov-report=html

# ── Evals ──────────────────────────────────────────────────────────────────────
evals: ## Run the eval suite in Docker sandboxes (usage: make evals MODEL=<openrouter id>[,<id>...])
	uv run python evals/run.py $(if $(MODEL),--model "$(MODEL)")

# ── Cleanup ────────────────────────────────────────────────────────────────────
clean: ## Remove Python cache, build artefacts, Electron out/dist
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name "*.egg-info" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name ".pytest_cache" -exec rm -rf {} + 2>/dev/null || true
	rm -rf apps/desktop/out apps/desktop/dist
