# syntax=docker/dockerfile:1

FROM node:22-slim AS frontend-builder
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim AS runtime
WORKDIR /app
RUN pip install --no-cache-dir uv

COPY backend/pyproject.toml backend/uv.lock* backend/alembic.ini ./backend/
COPY backend/app ./backend/app
COPY backend/migrations ./backend/migrations
RUN uv sync --project backend --no-dev

COPY --from=frontend-builder /src/frontend/build /app/web

ENV DATABASE_URL=sqlite:////app/data/app.db
ENV WEB_DIR=/app/web
EXPOSE 8000

CMD ["sh", "-c", "cd /app/backend && uv run --no-dev alembic upgrade head && exec uv run --no-dev uvicorn app.main:app --host 0.0.0.0 --port 8000"]
