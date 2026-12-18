FROM ghcr.io/astral-sh/uv:0.11.21 AS uv

FROM node:22-slim AS frontend

WORKDIR /frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend ./
RUN npm run build

FROM python:3.13-slim AS backend-builder

WORKDIR /app
COPY --from=uv /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY data ./data
COPY scripts ./scripts
RUN uv sync --frozen --no-dev \
    && .venv/bin/python scripts/build_graph_snapshot.py \
    && .venv/bin/python scripts/build_graph_snapshot.py --declaration data/manifests/dual-corridor.graph.v1.json \
    && .venv/bin/python scripts/precompute_graph_metrics.py --declaration data/manifests/dual-corridor.graph.v1.json

FROM python:3.13-slim AS runtime

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY --from=backend-builder /app/.venv ./.venv
COPY --from=backend-builder /app/app ./app
COPY --from=backend-builder /app/data ./data
COPY alembic.ini ./
COPY migrations ./migrations
COPY --from=frontend /frontend/dist ./app/static

RUN mkdir -p /app/data/local /app/data/phase5 \
    && groupadd --system railify \
    && useradd --system --gid railify --home-dir /app --shell /usr/sbin/nologin railify \
    && chown -R railify:railify /app

USER railify

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import os; from urllib.request import Request, urlopen; host = os.getenv('RAILIFY_ALLOWED_HOSTS', '127.0.0.1').split(',')[0].strip() or '127.0.0.1'; urlopen(Request('http://127.0.0.1:8000/healthz', headers={'Host': host}), timeout=2).read()"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
