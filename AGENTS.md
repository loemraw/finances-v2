# AGENTS.md

Operational guide for working in `finances-v2`.

## Commands

`just` is the entry point for people and agents. Run `just --list` to see every recipe, and write the `just` form in docs whenever a recipe exists.

- **Add a recipe** for any repo task someone is expected to run more than once. One-off commands (such as running a single test file) and scripts only called by other scripts don't need one.
- **Keep recipes thin:** flags, branching, and state belong in `dev/` or `scripts/`; the recipe calls them.
- **Recipes never define their own arguments.** A recipe can give a command a short name (`just reset` runs `./dev/stack reset`). If the script takes arguments, forward them with `[positional-arguments]` and `"$@"`, which preserves quoting (`{{args}}` does not).
- **CI and scripts call the underlying scripts directly**, so they don't depend on `just`.

## Local isolated stack

Run the real FastAPI backend, real SQLite database (WAL mode + strict ledger triggers), Vite/SPA unified origin, and local HTTP boundary fakes for SimpleFIN and Plaid:

```sh
just up                          # Start dev stack (app http://127.0.0.1:5180, API :8180, fakes :9181/:9182)
just down                        # Stop dev stack
just reset                       # Wipe isolated .local/dev state, re-migrate, and re-seed
just reset --seed-profile empty  # Reset to empty-state seed
just seed                        # Seed database idempotently if empty
just status                      # Check running services
just logs                        # Tail recent service logs
```

Dev (`5180/8180/9181/9182`), explore (`8190/9191/9192`), and acceptance tests (ephemeral ports + `tmp_path`) use separate ports and isolated state directories under `.local/`.

## Tests and verification

Test ownership is split by directory:
- `tests/unit/` and `frontend/src/lib/ui/*.test.ts`: fast builder-owned unit, primitive, trigger, and layering guardrail tests.
- `tests/acceptance/`: owner-owned black-box tests running against a freshly booted isolated stack.

Run the single verification command (exact CI gate):

```sh
just check
```

Targeted runs:
- `just test-unit` — frontend Vitest + backend `pytest tests/unit`
- `just test-acceptance` — builds SPA and runs `pytest tests/acceptance`
- `just gen-client` — regenerate `frontend/src/lib/api/schema.ts` whenever backend routes/schemas change (`just check` fails on contract drift)

## Frontend explorer and visual audit

Drive the live built app in a deterministic Playwright Chromium container against the isolated `explore` stack:

```sh
just explore start --device desktop         # or --device phone, --seed-profile empty
just explore do click button "Refresh status"
just explore do simplefin fail 401          # or plaid fail 401 / reset
just explore do audit                       # layout, overflow, touch-target, naming, and contrast audit
just explore coverage                       # V8 JavaScript coverage report
just explore stop                           # stop container and tear down explore stack
```

Screenshots and V8 coverage are saved under `tests/explore/output/`. Visual review compares desktop + phone screenshots against `DESIGN.md` with zero console errors, network failures, or layout warnings.

## Architectural boundaries and invariants

- **Strict git-like database history (`backend/app/ledger.py`):** Every write to any domain table must run inside `with ledger_commit(session, actor=..., reason=...):`. SQLite `BEFORE` triggers abort untracked writes, `AFTER` triggers capture exact row snapshots into append-only `ledger_patch`, `ledger_commit` enforces a linear `parent_id` chain, and both history tables refuse `UPDATE` and `DELETE`. Any Alembic migration adding or altering tables must call `install_ledger_triggers()` (enforced by `tests/unit/test_schema_triggers.py`). Register sensitive encrypted columns in `REDACTED_COLUMNS` so secrets never enter `ledger_patch`.
- **Backend layering (`tests/unit/test_layering.py`):** `app/models/` stays pure ORM; `app/services/` owns business logic and external provider HTTP adapters (no FastAPI imports); `app/routers/` delegates to services (no ORM model imports).
- **External boundaries:** SimpleFIN and Plaid calls use configurable base URLs (`SIMPLEFIN_BASE_URL`, `PLAID_BASE_URL`) backed locally by `dev/fakes/`. Never mock internal app logic in acceptance tests.
- **Design baseline & shared UI primitives:** Visual principles and theming conventions live in `DESIGN.md`; code is the source of truth for exact tokens and `.ui-*` / `data-ui` selectors (`frontend/src/lib/design/`, with unlayered overrides in `custom.css`, and canonical UI primitives in `frontend/src/lib/ui/`). Route code must import shared primitives from `$lib/ui`, never import headless UI libraries or raw CSS directly (except `+layout.svelte`), and never use raw hex colors or inline `style=` attributes.
- **Suppressions:** Bare `# noqa`, `# type: ignore`, `@ts-ignore`, `@ts-nocheck`, `eslint-disable`, and `.skip`/`.only` tests fail CI unless explicitly annotated with `APPROVED: <reason>`.

## PR policy

- Default merge strategy: **squash-merge** with a concise commit title.
- All PRs must pass `.github/workflows/ci.yml` (`just check` locally). Autonomous merges are not enabled unless explicitly approved by the owner.
