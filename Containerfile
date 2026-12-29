# carddav-mcp: MCP server over streamable HTTP, at /mcp on port 8000.

FROM docker.io/library/python:3.15.3-trixie@sha256:75ff2c421ef26d5a83ea3bfa5296d8fb66942745325809744f930547dc74067d AS build-python

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

# Must satisfy `required-version` in pyproject.toml ([tool.uv]).
COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /uvx /bin/

WORKDIR /app

# Dependencies first, so that source edits don't invalidate this layer.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache \
    uv sync --locked --no-install-project --no-dev

# README.md and the licenses are read by the uv_build backend (readme, license-files).
COPY src/ src/
COPY README.md LICENSE LICENSE-MIT ./
RUN --mount=type=cache,target=/root/.cache \
    uv sync --locked --no-dev --no-editable

FROM docker.io/library/python:3.15.3-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN addgroup --system --gid 1001 appuser && adduser --system --uid 1001 --no-create-home --ingroup appuser appuser

WORKDIR /app
COPY --from=build-python /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH"
# Numeric, so that Kubernetes can check runAsNonRoot.
USER 1001

# The server writes nothing to disk and runs with a read-only root filesystem.
EXPOSE 8000
ENTRYPOINT ["carddav-mcp"]
