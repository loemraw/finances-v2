# finances-v2

Greenfield self-hosted personal finance project scaffolded with software-factory fundamentals:
- **Backend:** FastAPI + SQLAlchemy + Alembic + SQLite (WAL mode) with a strict SQLite trigger-enforced git-like commit & row-patch history engine (`backend/app/ledger.py`).
- **Frontend:** SvelteKit + TypeScript + OpenAPI-generated client (plain semantic HTML scaffold; design system to be defined in `DESIGN.md`).
- **Local harness:** Isolated one-command stack (`./dev/stack`), thin HTTP boundary fakes for SimpleFIN and Plaid (`dev/fakes/`), separated unit/acceptance tests, single CI verification gate (`./scripts/check`), and deterministic Docker Playwright explorer (`./dev/explore`).

## Quick start

```sh
just install        # install Python (uv) and Node dependencies
./dev/stack up      # start isolated local stack (http://127.0.0.1:5180)
./scripts/check     # run full lint, typecheck, contract, unit, build, and acceptance checks
```

See [AGENTS.md](AGENTS.md) for operational commands and [DESIGN.md](DESIGN.md) for the visual baseline.
