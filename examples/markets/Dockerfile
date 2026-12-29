# The markets demo on the server image. From the repository root: make docker-demo
#
# For your own layer, do the same: copy your models in, install what they need, and set
# SEMANTIDO_MCP_MODELS (and SEMANTIDO_MCP_DATABASE_URL, for the server to run queries).
FROM semantido-mcp

USER root
COPY examples ./examples
RUN python -m examples.markets.data data/markets.db
USER app

# The demo data ends on 2026-12-16, so "today" is frozen the day after.
ENV SEMANTIDO_MCP_MODELS=examples.markets \
    SEMANTIDO_MCP_DATABASE_URL=sqlite:///data/markets.db \
    SEMANTIDO_MCP_TODAY=2026-12-17
