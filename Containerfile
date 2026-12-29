# carddav-mcp: MCP server over streamable HTTP, at /mcp on port 8000.

FROM docker.io/library/python:3.14.11-trixie@sha256:1a2244eb9c1f40330594e20bc12c862ec8c3aba4ad6f8d027305f24e5330f561 AS build-python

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

# README.md and LICENSE are read by the uv_build backend (readme, license-files).
COPY src/ src/
COPY README.md LICENSE ./
RUN --mount=type=cache,target=/root/.cache \
    uv sync --locked --no-dev --no-editable

FROM docker.io/library/python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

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
