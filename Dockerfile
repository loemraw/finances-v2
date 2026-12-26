# syntax=docker/dockerfile:1

FROM node:22-slim AS frontend-builder
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim AS hledger
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl
COPY scripts/install-hledger /src/scripts/install-hledger
RUN /src/scripts/install-hledger

FROM python:3.13-slim AS runtime
WORKDIR /app
# The books' history is a git repository.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv

COPY backend/pyproject.toml backend/uv.lock* ./backend/
COPY backend/app ./backend/app
RUN uv sync --project backend --no-dev

COPY --from=hledger /src/.local/bin/hledger /usr/local/bin/hledger
COPY --from=frontend-builder /src/frontend/build /app/web

ENV BOOKS_DIR=/app/data/books
ENV CONNECTIONS_DIR=/app/data/connections
ENV WEB_DIR=/app/web
EXPOSE 8000

CMD ["sh", "-c", "cd /app/backend && exec uv run --no-dev uvicorn app.main:app --host 0.0.0.0 --port 8000"]
