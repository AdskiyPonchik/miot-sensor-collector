FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first, so that code changes do not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev

COPY alembic.ini ./
COPY migrations ./migrations
COPY config ./config
COPY tools ./tools

ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000

# Bring the schema up to date, then serve.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn miot_collector.main:app --host 0.0.0.0 --port 8000"]
