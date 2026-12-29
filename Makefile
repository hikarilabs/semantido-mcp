.PHONY: install demo-db demo run check test lint format build publish docker docker-demo

install:
	uv sync

# The markets demo database, data/markets.db (rebuilt from a fixed seed).
demo-db:
	uv run python -m examples.markets.data data/markets.db

# The demo over HTTP, configured by .env (cp .env.example .env first).
demo: demo-db run

# Serve whatever .env and the environment configure.
run:
	uv run semantido-mcp

# Lint the configured layer and check the database matches it.
check:
	uv run semantido-mcp check

test:
	uv run pytest

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

# The sdist and the wheel, in dist/, checked the way PyPI will.
build:
	uvx hatch build --clean
	uvx twine check --strict dist/*

# Upload to PyPI, after a fresh build. Asks for credentials: user __token__, then an API token.
publish: build
	uvx hatch publish

# The server image, with no models in it.
docker:
	docker build -t semantido-mcp .

# The markets demo, built on the server image.
docker-demo: docker
	docker build -t semantido-mcp-demo -f examples/markets/Dockerfile .
