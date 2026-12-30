.PHONY: install dev chat check-tools approve-tools test test-live lint format eval eval-local \
	warehouse before-after

# The before/after comparison shares one database with semantido-mcp: both servers must query the
# same SQLite file (make demo-db in the repo root builds it). Override to point elsewhere.
WAREHOUSE_DB ?= ../../data/markets.db

install:
	uv sync

dev:
	uv run langgraph dev

chat:
	uv run python scripts/chat.py

check-tools:
	uv run python scripts/mcp_tools.py check

approve-tools:
	uv run python scripts/mcp_tools.py approve

test:
	uv run pytest

test-live:
	uv run pytest -m integration

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

eval:
	uv run python -m evals.run_evals

eval-local:
	uv run python -m evals.run_evals --local

warehouse:
	WAREHOUSE_DB=$(WAREHOUSE_DB) uv run python -m evals.warehouse_server

before-after:
	uv run python -m evals.before_after
