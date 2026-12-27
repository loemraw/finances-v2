set shell := ["bash", "-euo", "pipefail", "-c"]

# List available tasks
default:
    @just --list

# Install backend and frontend dependencies, and hledger into .local/bin
install:
    uv sync --project backend
    npm --prefix frontend ci
    ./scripts/install-hledger

# Start the isolated local dev stack (Vite proxy + FastAPI + stand-ins for SimpleFIN & Plaid)
[positional-arguments]
up *args:
    ./dev/stack up "$@"

# Stop the local dev stack
[positional-arguments]
down *args:
    ./dev/stack down "$@"

# Start over with new made-up books and fakes (--seed-profile realistic|empty)
[positional-arguments]
reset *args:
    ./dev/stack reset "$@"

# Start made-up books if there are none yet (--seed-profile realistic|empty)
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
    uv run --project backend ruff check --fix backend/app dev tests/unit tests/acceptance tests/plaid
    uv run --project backend ruff format backend/app dev tests/unit tests/acceptance tests/plaid
    npm --prefix frontend run format

# Run fast unit tests only
test-unit:
    npm --prefix frontend run test:unit
    PYTHONPATH="$PWD:$PWD/backend" uv run --project backend pytest -q -n auto tests/unit

# Run owner-owned black-box acceptance tests only
test-acceptance:
    npm --prefix frontend run build
    PYTHONPATH="$PWD:$PWD/backend" uv run --project backend pytest -q tests/acceptance

# Run the tests against Plaid's sandbox (needs PLAID_CLIENT_ID_FILE, PLAID_SECRET_FILE and a network)
test-plaid:
    npm --prefix frontend run build
    PYTHONPATH="$PWD:$PWD/backend" uv run --project backend pytest -q tests/plaid

# Full verification suite (CI parity)
check:
    ./scripts/check
