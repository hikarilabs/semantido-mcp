.PHONY: install dev chat check-tools approve-tools test test-live lint format eval eval-local \
	warehouse before-after

DB ?= ../semantido-mcp/data/markets.db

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
	uv run python -m evals.warehouse_server --database $(DB)

before-after:
	uv run python -m evals.before_after
