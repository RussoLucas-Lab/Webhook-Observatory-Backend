FROM python:3.13-slim AS base

COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /bin/uv

# The venv lives outside /app so bind mounts never hide it.
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH

WORKDIR /app
RUN useradd --create-home app && chown app:app /app
COPY pyproject.toml uv.lock ./


# Development image: includes pytest and Ruff. Used by compose.yaml.
FROM base AS dev
# Dependencies first: this layer is reused until the lockfile changes.
RUN uv sync --frozen --no-install-project
COPY --chown=app:app . .
USER app


FROM base AS runtime
RUN uv sync --frozen --no-install-project --no-dev
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./
USER app
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--ws", "none"]
