# Local development helpers. Deployment to Databricks is done with agent/03_deploy_agent.
FRONTEND_DIR := frontend_application/frontend

.PHONY: help install build-frontend dev test lock clean

help:
	@echo "install         Install Python deps from uv.lock (+ dev tools) and frontend packages"
	@echo "build-frontend  Build the React UI into $(FRONTEND_DIR)/build-chat-app"
	@echo "dev             Run the app locally on http://localhost:8000 (uses .env)"
	@echo "test            Run the offline test suite"
	@echo "lock            Re-resolve uv.lock after editing pyproject.toml"
	@echo "clean           Remove local build artifacts"

install:
	uv sync --group dev
	npm --prefix $(FRONTEND_DIR) ci

build-frontend:
	npm --prefix $(FRONTEND_DIR) run build

dev:
	uv run uvicorn frontend_application.main:app --reload --port 8000

test:
	uv run --group dev pytest

lock:
	uv lock

clean:
	rm -rf $(FRONTEND_DIR)/build-chat-app $(FRONTEND_DIR)/node_modules .venv .pytest_cache chat_history.db
