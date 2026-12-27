# AGENTS.md

Operational guide for working in `finances-v2`. Work here follows the `software-factory` skill.

## Commands

`just` is the entry point for people and agents. Run `just --list` to see every recipe, and write the `just` form in docs whenever a recipe exists.

- **Add a recipe** for any repo task someone is expected to run more than once. One-off commands (such as running a single test file) and scripts only called by other scripts don't need one.
- **Keep recipes thin:** flags, branching, and state belong in `dev/` or `scripts/`; the recipe calls them.
- **Recipes never define their own arguments.** A recipe can give a command a short name (`just reset` runs `./dev/stack reset`). If the script takes arguments, forward them with `[positional-arguments]` and `"$@"`, which preserves quoting (`{{args}}` does not).
- **CI and scripts call the underlying scripts directly**, so they don't depend on `just`.

## Local isolated stack

Run `just install` once in every new checkout or worktree. It also puts hledger in `.local/bin/hledger`; set `HLEDGER_BIN` to use another one. Then run the real FastAPI backend on real hledger books, Vite/SPA unified origin, a stand-in for SimpleFIN, and one that passes everything on to Plaid's sandbox:

```sh
just up                          # Start dev stack and print its addresses
just down                        # Stop dev stack
just reset                       # Wipe isolated .local/dev state and make new books
just reset --seed-profile empty  # Start over with empty books
just seed                        # Make books if there are none yet
just status                      # Check running services and print their addresses
just logs                        # Tail recent service logs
```

Syncs by themselves are off there. To see them, set `SYNC_TIMES`, such as `SYNC_TIMES=06:30,18:30 just up`.

Plaid needs keys, also locally: put those of its sandbox in two files, and name them in `PLAID_CLIENT_ID_FILE` and `PLAID_SECRET_FILE` before `just up`. Without them everything but Plaid works.

Every checkout runs its own stack and explorer, so worktrees can run side by side:

- **Main checkout:** fixed ports, dev (`5180/8180/9181/9182`) and explore (`8190/9191/9192`). `up` fails if one is taken. A separate clone counts as a main checkout.
- **Linked worktree:** its own free ports, remembered in `.local/`. Read the addresses from `just up` or `just status`.

Dev and explore keep separate state directories under `.local/`. Acceptance tests use ephemeral ports and `tmp_path`.

Frontend and backend edits take effect in a running dev stack. `just explore start` always builds the frontend first.

The `realistic` seed (`backend/app/services/seed.py`) is a year of made-up books ending today, with one transaction still to come. The same day always gives the same books. They're ordinary journal files in `.local/dev/books`, so `.local/bin/hledger -f .local/dev/books/main.journal balance` works on them, and the app shows what you edit there by hand.

## Tests and verification

Tests are split by directory:

- `tests/unit/` and `frontend/src/**/*.test.ts`: fast unit, primitive, books engine, and layering guardrail tests. The backend's run in parallel, because the engine's start hledger many times.
- `tests/acceptance/`: black-box tests running against a freshly booted isolated stack. They belong to the owner, and only the owner decides to change one.

Run the single verification command (exact CI gate):

```sh
just check
```

Targeted runs:

- `just test-unit` — frontend Vitest + backend `pytest tests/unit`
- `just test-acceptance` — builds SPA and runs `pytest tests/acceptance`
- `just test-plaid` — runs `tests/plaid` against Plaid's sandbox. It needs the keys and a network, so it isn't part of `just check`
- `just gen-client` — regenerate `frontend/src/lib/api/schema.ts` whenever backend routes/schemas change (`just check` fails on contract drift)

Checking one part:

```sh
PYTHONPATH="$PWD:$PWD/backend" uv run --project backend pytest -q -n auto tests/unit/test_books.py  # one backend test file
npm --prefix frontend run test:unit -- src/lib/ui/primitives.test.ts                         # one frontend test file
uv run --project backend mypy --config-file backend/pyproject.toml backend/app               # backend types
npm --prefix frontend run check                                                              # frontend types
```

The same `pytest` command runs one acceptance test file. Those tests serve `frontend/build`, so run `npm --prefix frontend run build` first if the frontend changed.

## Frontend explorer and visual audit

Drive the live built app in a deterministic Playwright Chromium container against the isolated `explore` stack:

```sh
just explore start --device desktop         # or --device phone, --seed-profile empty
just explore do click link "By asset"
just explore do simplefin fail 401          # or reset
just explore do plaid connect               # or give_up / finish / fail ITEM_LOGIN_REQUIRED / reset
just explore do audit                       # layout, overflow, touch-target, naming, and contrast audit
just explore coverage                       # V8 JavaScript coverage report
just explore stop                           # stop container and tear down explore stack
```

Screenshots and V8 coverage are saved under `tests/explore/output/`. Visual review compares desktop + phone screenshots against `DESIGN.md` with zero console errors, network failures, or layout warnings.

## Architectural boundaries and invariants

- **hledger books (`backend/app/books/`):** The app's only store is a folder of hledger journal files (`BOOKS_DIR`), with git as the history. There is no database.
  - **Only `Books` touches the folder.** Read with `report`, `lines` and `entry`, and write inside `with books.write("message") as draft:`. Take every number from an hledger report, and pass search text from people through `search_terms` in `app/services/search.py`, so that it never becomes an option.
  - **Every new state goes through `accept.py`**, which has hledger check a copy and gives each transaction its `id:` tag. Nothing may reach the files without it. It has hledger confirm only what differs from the last accepted state, because listing everything takes seconds with years of data; its docstring says what must hold for that to be safe.
  - **Each hledger process costs about 0.1 s, and a write waits for them.** Ask for several things in one with `outputs`, and take names from `names()`, which the last check has listed. To make sure that hledger reads something as it was meant, use `draft.confirm`, which runs beside the check.
  - **Nothing may fail once a save counts**, because that would look as if it was refused. So the answer to a save is worked out before it's written, with `draft.foresee` (`foresee` in `overview.py`), and never read back afterwards. What only the app can't cope with, such as an amount without an asset, is refused in `Hledger.check` like anything hledger refuses.
  - **Nobody else can write while a `books.write` block is open.** For what takes longer than a usual save, such as a sync, use `books.prepare_and_write`, which holds up others only while the files are replaced. It calls the work again if someone saved in the meantime.
  - **Only `store.py` changes files, and only in `apply`.** Its docstring explains how a write survives a kill at any point, and the order of the three locks. Keep that true when you change it.
  - **An undo names the change it took back** in the last line of its commit (`Undoes: <id>`), which `history()` turns into `undone`. The message people see leaves that line out. Two changes can also clash in a way the files don't show, such as targets that add up. `undo` takes a `judge` for that, so the engine needn't know what a target is.
  - **`Books.before(moment)`** gives the books as they were, in a folder of their own. It takes no lock, so a write goes on meanwhile.
  - **git runs only through `git.py`**, with plumbing commands, a named repository and none of the person's own git settings. hledger runs only through `hledger.py`, always with `-n`.
  - **People edit the files by hand.** Never overwrite text the engine hasn't just read, and never reformat what wasn't edited.
  - The package imports nothing from FastAPI.
- **What the app keeps in `accounts.journal`:** An account's kind, bank, last digits, whether it's an everyday account and when it was closed are tags on its `account` line (`kind:`, `bank:`, `last4:`, `everyday:`, `closed:`), and so is the category that the budget shows it under (`budget:`). The main asset and longer names are tags on `commodity` lines (`main:`, `name:`). Set them with `draft.tag_account` and `draft.tag_asset`, which leave everything else on the line alone.
- **Transactions (`app/services/transactions.py`, `transaction_edits.py`):** `!` before the payee means to review, `*` reviewed, and what's after a `|` is the note. Lists come from `print -O csv`, which is ten times as fast as JSON and exact. Change a category or a mark with `draft.set_account` and `draft.set_mark`, which leave every other character alone. Never ask about one transaction by `tag:^id$` alone: that also finds postings of others with the same `id:`. A save sends the text that someone saw as `expected`, never one that's loaded for it, and "Mark all" sends the list's `to_review_version`.
- **Text that isn't saved yet (`app/books/reading.py`):** `POST /api/entries/read` has hledger read a text at the place it would be saved to, with everything there that says how to read it, and in a copy without the other transactions. It reads the whole books only if they matter, for a balance (`= 100 USD`) or for shares sold by lot. What it says must be what's saved, so anything new that changes how a text is saved belongs there too. The request names the transaction (`id`), because where it stands matters to a balance. Why hledger refuses a text is said in our own words by `app/books/refusals.py`, the only place that goes by what hledger prints. What it doesn't know gets a general sentence, never hledger's own output. The app never says by itself what a text means, with one exception: `app/books/lost.py` refuses a text in which an account became part of the payee, the note or a comment, or in which nothing moves any more. hledger accepts that, but it's what a deleted line break leaves. That's only for text people write, not for what a sync writes, and what an entry had before stays allowed. `composer/paint.ts` only chooses colors, and the buttons (`composer/actions.ts`) go by the lines that hledger's last answer names.
- **New categories in a text:** hledger would take any name, so saving one that isn't in the books is refused, unless the save names it in `new_categories`. Then it's declared in the same change, and undone with it.
- **What's typed and not saved (`transactions/kept.svelte.ts`, `new/form.svelte.ts`):** Kept for as long as the tab is open, and the browser asks before it closes. A save lets go only of the text that it saved, as someone may have typed on. `clearUnsaved()` forgets all of it, as a new tab does.
- **The text editor (`frontend/src/lib/ui/editor.ts`):** CodeMirror, loaded only when a row is opened. Its labels are widgets inside of a line. Block widgets between the lines would be the obvious thing on a phone, but Chrome then joins two lines when someone types at the end of the first. Enter and Tab take a suggestion also before the list is drawn, and a list with nothing to take closes before Tab moves on. Otherwise the focus lands in the list, and CodeMirror fails when it draws it anew. The text needs a `white-space` that keeps spaces, in every part of a line. Otherwise Safari types protected ones, which hledger takes for letters.
- **What the app keeps in `budget.journal`:** A target is a rule for one account or category: `~ monthly from 2026-12`, with `to 2027-03` if it ends, and one posting such as `(Expenses:Food)  600.00 USD`. The tag `only-this-month:` on the rule marks a month that was set by itself. `app/books/rules.py` reads and changes only rules of this form. Any other rule still counts, and nothing in the app changes it. Comments on a rule stay when its target or its first month changes.
- **Budget figures (`app/services/budget.py`, with what happened in `tally.py`)** come from two kinds of questions to hledger. What happened is asked without `-M`, because that would stretch the current month to its end and count later transactions. The targets are asked for whole months, because half a month would cut a `~ weekly` one short. Both name the everyday accounts with `acct:`, because `tag:everyday` also finds transactions that someone tagged that way. In, out and unexplained add up the other side of the everyday accounts, which equals their own change only if each transaction balances within the month. `not_shown` is the rest, asked for with `--pivot id`.
- **What changed (`app/services/changes.py`) must add up in full digits.** What prices did is an asset's value at the end, without its value at the start and what was paid for it in between. What money did is the other side of that. So purchases count at what was paid (`worth_then` in `prices.py`), and what's left is given out as `not_explained`. Cash flow (`flow.py`) and `counted` of a list of transactions value everything the same way, so a figure always agrees with the transactions it links to. An answer that takes more than one question to hledger goes through `Books.at_once`, which asks again if something was saved in between. A page asks about days up to `today` of `/api/book`, because the browser's own can be a day ahead. Link a figure with `figureAddress` in `navigation.ts`, which has the list say what counted.
- **Bank sync:** `bank_sync.py` is what the routes call. `bank_service.py` says what it needs from a service that reaches banks, and `simplefin.py` and `plaid.py` are the two, with everything special about each (`plaid_answers.py` reads what Plaid says). `bank_books.py` brings what a bank says into the books without knowing which service it came through. `bank_moves.py` takes a move apart, and `joining.py` makes one of two transactions where a person has to say so. The lines of both in `bank.journal` then name the move, with `written` only if both halves came from banks. Neither loses a note or a comment.
  - **`bank.journal`** has a comment line of JSON for each transaction that a bank sent, and for how far each account is. It's what keeps anything from coming in twice, and it's part of the books, so that undoing a sync undoes it too. Every sync that finds something renews the lines of all its accounts (`saved`), so an older one can only be undone after the newer ones. Its format is described in `bank_journal.py`.
  - **The tags `synced:` and `owed:`** on an `account` line say which account at the bank it is, and whether the bank gives debt as a positive number. Without `owed:`, nobody has said so yet, and the first positive balance asks. Plaid always gives it the same way, so nobody is asked there.
  - **The access to a bank is a password.** It's only in `CONNECTIONS_DIR`, encrypted with the key in `FERNET_KEY_FILE`, and never in the books, an answer, a log or an error. So `simplefin.py` and `plaid.py` pass no error from below on, and the HTTP library's log is off. The same goes for Plaid's keys and its public tokens.
  - **Making one transaction of two, or two of one, changes no balance.** An update by hand (`= 500 USD`) counts from its place in the file, also within a day. So `places.py` looks for a day and a place on the right side of every update.
    - **A sync** joins two halves only if every update stays right, also those of past days. An account that isn't everyday ends at what its bank says, so the move goes before that balance, also if the same sync records it later on. If there's no such place, they stay two.
    - **Joining by hand** needs only what the accounts have today and in the end to stay right. hledger confirms that before it's saved, and otherwise it's refused.
    - **Taking apart** is never refused, or nobody could get rid of a move that was recognized wrongly. If a half's real day is on the other side of an update than the move was, that half counts on its real day, and only then may its account's balance change.
  - **What a sync finds in the books stays as it is.** Its line in `bank.journal` names the entry without `written`, so that no later sync rewrites it.
  - **An account comes in whole or not at all.** If it has a problem in its first sync, it isn't added, because its opening balance would be wrong. It stays among those left out and says why.
  - **How far an account is** (`synced`) moves no further than the day on which the service last heard from its bank, because the rest may come weeks later.
  - **One account never stops the others.** What can't be read or brought in is that account's `problem`, and nothing of it comes in. If a sync is refused or fails, `find_refused` finds out which accounts it's about, and the rest is tried again without them.
  - **Every connection also syncs by itself** at `SYNC_TIMES` (`schedule.py` and `Banks.sync_due`). What's due is worked out from `last_sync` in `CONNECTIONS_DIR` and asked every minute, so a restart, a sync by hand or one that's in the way needs nothing special. Every sync that was tried is noted there, also one that failed, because otherwise it would be tried again each minute. That includes one that failed before the bank was asked, such as with a full disk, and what can't be stored then is kept in memory. Only a refusal by the app's own limit and another sync in the way don't count as tried. Every moment that's kept may lie in the future, because the clock can have been wrong.
  - **An alert is worked out, not stored** (`alerts.py`). `Problem.needs` says what only the person can do, `synced` at each account when a sync last got everything for it, and `day` when its bank last sent anything. A bank counts as quiet by the login there and not by its name, and all accounts of the login count.
  - **SimpleFIN turns an access off if it's asked too often.** Count every request with `Connection.count_request` before making it. A setup token works once, so whatever can fail is tried before exchanging it.
  - **Plaid's trial plan allows 10 connections in total**, also counting the ones that are gone. So one that someone made at Plaid is never lost: each page that was opened is kept in `CONNECTIONS_DIR` until its outcome is known, and the access is stored before anything else.
  - **Plaid first answers with part of the history, without saying so.** Only `transactions_update_status` tells when all of it is there. "Bring in" waits for that, for up to `PLAID_HISTORY_WAIT_SECONDS` (120, and 0 asks once), without holding up the books.
  - **That's about the time of connecting, so it says nothing about an account that's shared later.** Plaid lists such an account first, then has its last 30 days, and then the rest. `last_successful_update` moves with each part, usually before the person has left Plaid's page. So the account comes in once it has a transaction from before those 30 days, or once nothing has come for `PLAID_HISTORY_QUIET_SECONDS` (600). Until then it stays out, and the others go on. `Shared` in `connections.py` keeps this for each account until its history has been there, whichever way the app found it and whatever was brought in or undone meanwhile. What Plaid still has from before an account was taken back doesn't count.
  - **Someone is done at Plaid's page as soon as it has shown `CONNECTED`** when they log in again or choose accounts. The visit only gets a `finished_at` after the next question, which many won't answer. Its public token is for the same connection and is never exchanged.
- **Exact amounts:** hledger's JSON reports round to 10 decimals. Read amounts from CSV reports made with `exactly(...)`, and give them out as strings. The browser never adds or multiplies money. `formatQuantity(amount, asset)` shows every quantity on the pages: a currency gets at least its usual decimals, and anything else stays as recorded.
- **Net worth, banks, accounts and "by asset" add up the same holdings** (`app/services/overview.py`), so they can't disagree. hledger says how much an account holds and what one is worth, and the app multiplies and adds up exactly. What an account is comes from its `account` line in `accounts.journal`. Never ask hledger by tag for that, because its queries also find the tags of transactions. And never use `--pivot cur`, because it doesn't tell apart the assets of one posting.
- **Text from people** goes into a journal line only after `checked` in `app/services/accounts.py`, and text from banks through `app/services/bank_text.py`, because a `;`, a line break or two spaces would change what the line means.
- **Backend layering (`tests/unit/test_layering.py`):** `app/services/` owns business logic and external provider HTTP adapters (no FastAPI imports); `app/routers/` delegates to services. Services get the books from `app/books`, and only from what it exports.
- **External boundaries:** SimpleFIN and Plaid calls use configurable base URLs (`SIMPLEFIN_BASE_URL`, `PLAID_BASE_URL`). Locally, `dev/fakes/` is behind both. For SimpleFIN it makes everything up, and for Plaid it passes requests on to the sandbox and only stands for the person at Plaid's page. Never mock internal app logic in acceptance tests.
- **Design baseline & shared UI primitives:** Visual principles and theming conventions live in `DESIGN.md`; code is the source of truth for exact tokens and `.ui-*` / `data-ui` selectors (`frontend/src/lib/design/`, with unlayered overrides in `custom.css`, and canonical UI primitives in `frontend/src/lib/ui/`). Route code must import shared primitives from `$lib/ui`, never import headless UI libraries or raw CSS directly (except `+layout.svelte`), and never use raw hex colors or inline `style=` attributes.
- **Suppressions and skipped tests:** `tests/unit/test_layering.py` rejects lint and type suppressions and skipped or focused tests unless the same line carries `APPROVED: <reason>`. The approval is the owner's, so ask before adding one.

## PR policy

- Default merge strategy: **squash-merge** with a concise commit title.
- All PRs must pass `.github/workflows/ci.yml` (`just check` locally). Autonomous merges are not enabled unless explicitly approved by the owner.
