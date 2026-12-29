FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEV=1

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

COPY README.md LICENSE ./
COPY src ./src
COPY examples ./examples
RUN uv sync --frozen

# The markets demo, baked in. For your own layer, build an image FROM this one that installs your
# models package, then set SEMANTIDO_MCP_MODELS and SEMANTIDO_MCP_DATABASE_URL.
RUN .venv/bin/python -m examples.markets.data data/markets.db

RUN useradd --system --uid 10001 app
USER app

# Listening on all interfaces means callers must be checked: mount a tokens file and set
# SEMANTIDO_MCP_TOKENS_FILE, or set the SEMANTIDO_MCP_JWT_* settings. The audit log goes to
# stderr, for the platform's log collector.
ENV PATH="/app/.venv/bin:$PATH" \
    SEMANTIDO_MCP_TRANSPORT=http \
    SEMANTIDO_MCP_HOST=0.0.0.0 \
    SEMANTIDO_MCP_PORT=8100 \
    SEMANTIDO_MCP_MODELS=examples.markets \
    SEMANTIDO_MCP_DATABASE_URL=sqlite:///data/markets.db \
    SEMANTIDO_MCP_AUDIT_LOG=-
EXPOSE 8100
HEALTHCHECK --interval=30s --timeout=3s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/health', timeout=2)"

CMD ["semantido-mcp", "serve"]
