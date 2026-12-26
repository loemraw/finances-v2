set shell := ["bash", "-euo", "pipefail", "-c"]

# List available tasks
default:
    @just --list

# Install backend and frontend dependencies, and hledger into .local/bin
install:
    uv sync --project backend
    npm --prefix frontend ci
    ./scripts/install-hledger

# Start the isolated local dev stack (Vite proxy + FastAPI + fake SimpleFIN & Plaid)
[positional-arguments]
up *args:
    ./dev/stack up "$@"

# Stop the local dev stack
[positional-arguments]
down *args:
    ./dev/stack down "$@"

# Reset the isolated dev DB & boundary fakes and re-seed (--seed-profile realistic|empty)
[positional-arguments]
reset *args:
    ./dev/stack reset "$@"

# Seed the isolated dev DB if empty (--seed-profile realistic|empty)
[positional-arguments]
seed *args:
    ./dev/stack seed "$@"

# Show stack status
[positional-arguments]
status *args:
    ./dev/stack status "$@"

# Show recent stack logs
[positional-arguments]
logs *args:
    ./dev/stack logs "$@"

# Drive the app in the Playwright explorer (start, do STEP..., coverage, stop)
[positional-arguments]
explore *args:
    @./dev/explore "$@"

# Regenerate the TypeScript OpenAPI schema from FastAPI
gen-client:
    ./scripts/gen-api-client

# Format backend and frontend code
fmt:
    uv run --project backend ruff check --fix backend/app backend/migrations dev tests/unit tests/acceptance
    uv run --project backend ruff format backend/app backend/migrations dev tests/unit tests/acceptance
    npm --prefix frontend run format

# Run fast unit tests only
test-unit:
    npm --prefix frontend run test:unit
    PYTHONPATH="$PWD:$PWD/backend" uv run --project backend pytest -q tests/unit

# Run owner-owned black-box acceptance tests only
test-acceptance:
    npm --prefix frontend run build
    PYTHONPATH="$PWD:$PWD/backend" uv run --project backend pytest -q tests/acceptance

# Full verification suite (CI parity)
check:
    ./scripts/check
