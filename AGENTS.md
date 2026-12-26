# AGENTS.md

Operational guide for working in `finances-v2`. Work here follows the `software-factory` skill.

## Commands

`just` is the entry point for people and agents. Run `just --list` to see every recipe, and write the `just` form in docs whenever a recipe exists.

- **Add a recipe** for any repo task someone is expected to run more than once. One-off commands (such as running a single test file) and scripts only called by other scripts don't need one.
- **Keep recipes thin:** flags, branching, and state belong in `dev/` or `scripts/`; the recipe calls them.
- **Recipes never define their own arguments.** A recipe can give a command a short name (`just reset` runs `./dev/stack reset`). If the script takes arguments, forward them with `[positional-arguments]` and `"$@"`, which preserves quoting (`{{args}}` does not).
- **CI and scripts call the underlying scripts directly**, so they don't depend on `just`.

## Local isolated stack

Run `just install` once in every new checkout or worktree. It also puts hledger in `.local/bin/hledger`; set `HLEDGER_BIN` to use another one. Then run the real FastAPI backend, real SQLite database (WAL mode + strict ledger triggers), Vite/SPA unified origin, and local HTTP boundary fakes for SimpleFIN and Plaid:

```sh
just up                          # Start dev stack and print its addresses
just down                        # Stop dev stack
just reset                       # Wipe isolated .local/dev state, re-migrate, and re-seed
just reset --seed-profile empty  # Reset to empty-state seed
just seed                        # Seed database idempotently if empty
just status                      # Check running services and print their addresses
just logs                        # Tail recent service logs
```

Every checkout runs its own stack and explorer, so worktrees can run side by side:
- **Main checkout:** fixed ports, dev (`5180/8180/9181/9182`) and explore (`8190/9191/9192`). `up` fails if one is taken. A separate clone counts as a main checkout.
- **Linked worktree:** its own free ports, remembered in `.local/`. Read the addresses from `just up` or `just status`.

Dev and explore keep separate state directories under `.local/`. Acceptance tests use ephemeral ports and `tmp_path`.

Frontend and backend edits take effect in a running dev stack. `just explore start` always builds the frontend first.

The `realistic` seed is dated relative to the moment of seeding, and has budgets and funds.

## Tests and verification

Tests are split by directory:
- `tests/unit/` and `frontend/src/**/*.test.ts`: fast unit, primitive, trigger, and layering guardrail tests.
- `tests/acceptance/`: black-box tests running against a freshly booted isolated stack. They belong to the owner, and only the owner decides to change one.

Run the single verification command (exact CI gate):

```sh
just check
```

Targeted runs:
- `just test-unit` — frontend Vitest + backend `pytest tests/unit`
- `just test-acceptance` — builds SPA and runs `pytest tests/acceptance`
- `just gen-client` — regenerate `frontend/src/lib/api/schema.ts` whenever backend routes/schemas change (`just check` fails on contract drift)

Checking one part:

```sh
PYTHONPATH="$PWD:$PWD/backend" uv run --project backend pytest -q tests/unit/test_budgets.py  # one backend test file
npm --prefix frontend run test:unit -- src/lib/ui/primitives.test.ts                         # one frontend test file
uv run --project backend mypy --config-file backend/pyproject.toml backend/app               # backend types
npm --prefix frontend run check                                                              # frontend types
```

The same `pytest` command runs one acceptance test file. Those tests serve `frontend/build`, so run `npm --prefix frontend run build` first if the frontend changed.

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

- **Strict git-like database history (`backend/app/ledger.py`):** Every write to any domain table must run inside `with ledger_commit(session, actor=..., reason=...):`. SQLite `BEFORE` triggers abort untracked writes, `AFTER` triggers capture exact row snapshots into append-only `ledger_patch`, `ledger_commit` enforces a linear `parent_id` chain, and both history tables refuse `UPDATE` and `DELETE`. `verify_ledger_triggers()` (enforced by `tests/unit/test_schema_triggers.py`) compares every installed trigger body with the one the current columns, primary keys, and `REDACTED_COLUMNS` require, and reports missing, stale, tampered, and orphaned `trg_ledger_*` triggers. Register sensitive encrypted columns in `REDACTED_COLUMNS` so secrets never enter `ledger_patch`.
- **hledger books (`backend/app/books/`):** The engine that will replace the SQLite ledger. Nothing in the app uses it yet. Its data is a folder of hledger journal files, with git as the history.
  - **Only `Books` touches the folder.** Read with `report`, `lines` and `entry`, and write inside `with books.write("message") as draft:`. Take every number from an hledger report instead of adding up in Python, and pass search text from people through `query_terms`.
  - **Every new state goes through `accept.py`**, which has hledger check a copy and gives each transaction its `id:` tag. Nothing may reach the files without it. It has hledger confirm only what differs from the last accepted state, because listing everything takes seconds with years of data; its docstring says what must hold for that to be safe.
  - **Only `store.py` changes files, and only in `apply`.** Its docstring explains how a write survives a kill at any point, and the order of the three locks. Keep that true when you change it.
  - **git runs only through `git.py`**, with plumbing commands, a named repository and none of the person's own git settings. hledger runs only through `hledger.py`, always with `-n`.
  - **People edit the files by hand.** Never overwrite text the engine hasn't just read, and never reformat what wasn't edited.
  - The package imports nothing from FastAPI, SQLAlchemy or `app.models`.
- **Pre-v1 schema policy:** Until the first tagged release with real user data, `backend/app/models/` is the single schema source of truth and `backend/migrations/versions/0001_initial_schema.py` is the only Alembic revision. It builds the full schema (`Base.metadata.create_all` + `install_ledger_triggers`) via `alembic upgrade head`. Do not add incremental revisions (`0002+`) pre-v1; after changing a model, run `just reset` to recreate your local `.local/` databases. A database stamped with a removed revision is unsupported: `alembic upgrade head` fails with an unknown-revision error, so recreate it with `just reset`.
- **v1 migration freeze checklist** (run before tagging the first release with real data): (1) freeze `0001_initial_schema.py` into static DDL; (2) require incremental transactional Alembic revisions (`0002+`) that call `install_ledger_triggers_for_current_schema()` after altering tables; (3) add a repo-wide Alembic-vs-ORM schema parity guardrail (`upgrade head` plus incremental roundtrip compared with `Base.metadata.create_all`, including partial unique indexes).
- **Backend layering (`tests/unit/test_layering.py`):** `app/models/` stays pure ORM; `app/services/` owns business logic and external provider HTTP adapters (no FastAPI imports); `app/routers/` delegates to services (no ORM model imports).
- **External boundaries:** SimpleFIN and Plaid calls use configurable base URLs (`SIMPLEFIN_BASE_URL`, `PLAID_BASE_URL`) backed locally by `dev/fakes/`. Never mock internal app logic in acceptance tests.
- **Design baseline & shared UI primitives:** Visual principles and theming conventions live in `DESIGN.md`; code is the source of truth for exact tokens and `.ui-*` / `data-ui` selectors (`frontend/src/lib/design/`, with unlayered overrides in `custom.css`, and canonical UI primitives in `frontend/src/lib/ui/`). Route code must import shared primitives from `$lib/ui`, never import headless UI libraries or raw CSS directly (except `+layout.svelte`), and never use raw hex colors or inline `style=` attributes.
- **Suppressions and skipped tests:** `tests/unit/test_layering.py` rejects lint and type suppressions and skipped or focused tests unless the same line carries `APPROVED: <reason>`. The approval is the owner's, so ask before adding one.

## PR policy

- Default merge strategy: **squash-merge** with a concise commit title.
- All PRs must pass `.github/workflows/ci.yml` (`just check` locally). Autonomous merges are not enabled unless explicitly approved by the owner.
