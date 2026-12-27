# finances-v2

Self-hosted personal finance app:
- **Your data:** [hledger](https://hledger.org) journal files in one folder (`BOOKS_DIR`), with git as their history. You can read and edit them with any other tool.
- **Your banks:** SimpleFIN or Plaid, with the access encrypted outside the books (`CONNECTIONS_DIR`, with the key in `FERNET_KEY_FILE`). Plaid needs your own keys, in the files that `PLAID_CLIENT_ID_FILE` and `PLAID_SECRET_FILE` name. They sync at the times in `SYNC_TIMES` (`06:30,18:30` in the time zone of the server, and never if it's empty).
- **Backend:** FastAPI on the books engine (`backend/app/books/`), which gets every number from hledger.
- **Frontend:** SvelteKit + TypeScript + OpenAPI-generated client (shared UI primitives and design tokens; visual direction in `DESIGN.md`).
- **Local harness:** Isolated one-command stack (`just up`), stand-ins for SimpleFIN and in front of Plaid's sandbox (`dev/fakes/`), separated unit/acceptance tests, single CI verification gate (`just check`), and deterministic Docker Playwright explorer (`just explore`).

## Quick start

```sh
just install        # install Python (uv) and Node dependencies, and hledger
just up             # start isolated local stack and print its address
just check          # run full lint, typecheck, contract, unit, build, and acceptance checks
```

See [AGENTS.md](AGENTS.md) for operational commands and [DESIGN.md](DESIGN.md) for the visual baseline.
