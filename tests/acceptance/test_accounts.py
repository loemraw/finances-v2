"""Adding, changing, renaming and closing accounts, and the names that are refused."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest

from .driver import ASSETS, App, Folder, held, number, total

SAVINGS = "Assets:Ally Bank:Savings"
JOINT = "Assets:Ally Bank:Savings Joint"
CHECKING = "Assets:Ally Bank:Checking"
CARD = "Liabilities:Ally Bank:Card"


def test_where_each_kind_is_kept_and_whether_it_is_everyday(
    app: App, books: Folder
) -> None:
    books.fill(accounts=ASSETS)
    kinds = {
        "checking": ("Assets", True),
        "savings": ("Assets", True),
        "credit_card": ("Liabilities", True),
        "loan": ("Liabilities", False),
        "investments": ("Assets", False),
        "other": ("Assets", False),
    }

    everyday = set()
    for number_, (kind, (root, is_everyday)) in enumerate(kinds.items()):
        before = app.changes()
        body = {"name": f"My {kind}", "bank": "Ally Bank", "last4": f"000{number_}"}
        account = app.send("POST", "/api/accounts", {**body, "kind": kind})
        account_id = f"{root}:Ally Bank:My {kind}"
        assert {k: v for k, v in account.items() if k != "total"} == {
            "id": account_id,
            **body,
            "kind": kind,
            "everyday": is_everyday,
            "bank_says": None,
            "bank_problem": None,
            "budget_under": None,
            "closed": None,
            "updated": None,
            "holdings": [],
        }
        assert app.account(account_id) == account
        assert app.gained(before) == 1
        everyday |= {account_id} if is_everyday else set()

    # The budget will ask hledger for the everyday accounts.
    assert set(books.declared("tag:^everyday$")) == everyday
    assert set(books.declared("tag:^bank$=^Ally Bank$")) == set(app.accounts())
    assert books.declared("tag:^last4$=^0002$") == [
        "Liabilities:Ally Bank:My credit_card"
    ]


def test_an_account_needs_only_a_name_and_a_kind(app: App, books: Folder) -> None:
    books.fill(accounts=ASSETS)

    account = app.send("POST", "/api/accounts", {"name": "Safe", "kind": "other"})
    assert account["id"] == "Assets:Safe"
    assert (account["name"], account["bank"], account["last4"]) == ("Safe", None, None)
    assert "Assets:Safe" in books.declared()

    app.refused("POST", "/api/accounts", {"kind": "other"})
    app.refused("POST", "/api/accounts", {"name": "Boat", "kind": "boat"})


def test_a_name_can_be_used_once_per_bank(app: App, books: Folder) -> None:
    books.fill(accounts=ASSETS)
    body = {"name": "Main", "bank": "Ally Bank", "kind": "checking"}
    app.send("POST", "/api/accounts", body)

    app.refused("POST", "/api/accounts", body, status=409)
    # Also when hledger would keep it somewhere else.
    app.refused("POST", "/api/accounts", {**body, "kind": "loan"}, status=409)
    # hledger's queries ignore capitals, so these two would mix.
    app.refused("POST", "/api/accounts", {**body, "name": "mAIN"}, status=409)
    app.refused("POST", "/api/accounts", {**body, "bank": "ally bank"}, status=409)

    app.send("POST", "/api/accounts", {**body, "bank": "Chase"})
    app.send("POST", "/api/accounts", {"name": "Main", "kind": "checking"})
    assert set(app.accounts()) == {
        "Assets:Ally Bank:Main",
        "Assets:Chase:Main",
        "Assets:Main",
    }

    # A bank typed with other capitals is the one that's already there.
    travel = {"name": "Travel", "bank": "ally bank", "kind": "savings"}
    account = app.send("POST", "/api/accounts", travel)
    assert (account["id"], account["bank"]) == ("Assets:Ally Bank:Travel", "Ally Bank")
    assert app.get("/api/book")["banks"] == ["Ally Bank", "Chase"]


def test_changing_only_what_is_given(app: App, books: Folder) -> None:
    line = f"account {SAVINGS}  ; color:blue, kind:savings, bank:Ally Bank, everyday:"
    note = "    ; Opened with Sam in Lisbon, ask for the paper: folder 3\n"
    other = f"account {JOINT}  ; kind:savings, bank:Ally Bank, everyday:  \n"
    books.fill(
        accounts=f"{ASSETS}; My accounts\n{line}\n{note}\n{other}account Equity:Start\n",
        entries=f"{books.day(-9)} Start\n    {SAVINGS}  10 USD\n    Equity:Start",
    )
    before = app.account(SAVINGS)

    def change(**body: Any) -> dict[str, Any]:
        account: dict[str, Any] = app.send("PATCH", "/api/account", body, id=SAVINGS)
        assert account == app.account(SAVINGS)
        return {k: v for k, v in account.items() if v != before[k]}

    assert change(last4="4321") == {"last4": "4321"}
    assert change(everyday=False) == {"last4": "4321", "everyday": False}
    assert books.declared("tag:^everyday$") == [JOINT]
    assert change(closed="2026-03-01") == {
        "last4": "4321",
        "everyday": False,
        "closed": "2026-03-01",
    }
    assert books.declared("tag:^closed$=^2026-03-01$") == [SAVINGS]
    assert total(app.get("/api/accounts"))[0] != Decimal(10)
    assert change(closed=None, last4=None, everyday=True) == {}
    assert total(app.get("/api/accounts")) == (Decimal(10), [])
    assert set(books.declared("tag:^everyday$")) == {SAVINGS, JOINT}
    assert books.declared("tag:^closed$") == books.declared("tag:^last4$") == []

    # What the app doesn't know is still there, and so is every other line.
    text = books.text("accounts.journal")
    assert text.startswith(f"{ASSETS}; My accounts\n")
    assert text.endswith(f"{note}\n{other}account Equity:Start\n")
    assert books.declared("tag:^color$=^blue$") == [SAVINGS]


def test_an_account_that_is_not_there(app: App, books: Folder) -> None:
    books.fill(accounts=f"{ASSETS}account {SAVINGS}\n")

    # A name that only starts or ends the same is another account.
    for wrong in ("Assets:Ally Bank:Saving", "Ally Bank:Savings", "Assets:.*", ""):
        assert app.client.get("/api/account", params={"id": wrong}).status_code == 404
        app.refused("PATCH", "/api/account", {"last4": "1"}, status=404, id=wrong)
        body = {"asset": "USD", "quantity": "1", "date": books.day()}
        app.refused("POST", "/api/account/updates", body, status=404, id=wrong)


# {S} is the account that gets another name. The other names look like it.
RENAME_ACCOUNTS = """\
; Savings is what we live on when Ally Bank is closed
account {S}  ; kind:savings, bank:{B}, last4:1234, color:blue
    ; opened in Lisbon
account {S}:Goals
account Assets:Ally Bank:Savings Joint  ; kind:savings, bank:Ally Bank
account Assets:Ally Bank:Savings2  ; kind:savings, bank:Ally Bank
account Assets:Ally Bank:My Savings  ; kind:savings, bank:Ally Bank
account Assets:Ally Bank Two:Savings  ; kind:savings, bank:Ally Bank Two
account Assets:Savings:Ally Bank
account Expenses:Savings
account Equity:Start
"""

RENAME_BUDGET = """\
~ monthly  put aside
    {S}  100.00 USD
    {S}:Goals  50.00 USD
    Assets:Ally Bank:Savings Joint  -150.00 USD
"""

RENAME_ENTRIES = """\
{old} * (12) Savings  ; id:start, trip:Savings
    {S}  1,000.00 USD  ; from: grandma, color:red
    {S}:Goals  5.00 USD
    Assets:Ally Bank:Savings Joint  70.00 USD
    Assets:Ally Bank:Savings2  80.00 USD
    Assets:Ally Bank Two:Savings  90.00 USD
    Assets:Savings:Ally Bank  95.00 USD
    Equity:Start

{day} ! Moved | from Ally Bank  ; id:moved
    ; a line about it
    * {S}  -100.00 USD = 900.00 USD
    ! Assets:Ally Bank:My Savings  60.00 USD
    Expenses:Savings  40.00 USD
    ({S})  0.00 USD

{day} Tabs  ; id:tabs
\t{S}:Goals\t\t2.50 USD  ; monthly
\t{S}

{day} No room  ; id:room
  {S}  1 VTI @ 295.00 USD
  {S}
"""


def filled_for_rename(books: Folder) -> Callable[[str, str], dict[str, str]]:
    """Fill the books, and give what each file should say once the account has a name."""

    def files(name: str, bank: str) -> dict[str, str]:
        def written(text: str) -> str:
            days = {"old": books.day(-400), "day": books.day(-2)}
            for key, value in {"S": name, "B": bank, **days}.items():
                text = text.replace(f"{{{key}}}", value)
            return text

        return {
            "accounts": ASSETS + written(RENAME_ACCOUNTS),
            "budget": written(RENAME_BUDGET),
            "entries": written(RENAME_ENTRIES),
        }

    books.fill(**files(SAVINGS, "Ally Bank"))
    return files


@pytest.mark.parametrize(
    ("body", "expected", "bank"),
    [
        ({"name": "Rainy day (us)"}, "Assets:Ally Bank:Rainy day (us)", "Ally Bank"),
        ({"bank": "Ally"}, "Assets:Ally:Savings", "Ally"),
        ({"name": "Sav", "bank": "Chase"}, "Assets:Chase:Sav", "Chase"),
    ],
)
def test_a_new_name_or_bank_changes_every_file_and_nothing_else(
    app: App, books: Folder, body: dict[str, str], expected: str, bank: str
) -> None:
    files_named = filled_for_rename(books)
    before = app.accounts()
    files, balances = books.files(), books.balances()
    changes = app.changes()
    register = app.register(SAVINGS, "USD")
    assert held(before[SAVINGS]) == {"USD": Decimal("602.50"), "VTI": Decimal(1)}

    account = app.send("PATCH", "/api/account", body, id=SAVINGS)

    def renamed(name: str) -> str:
        is_it = name == SAVINGS or name.startswith(f"{SAVINGS}:")
        return expected + name.removeprefix(SAVINGS) if is_it else name

    # Every account keeps its balance, in the app and in hledger.
    assert account["id"] == expected
    assert books.balances() == {renamed(a): b for a, b in balances.items()}
    after = app.accounts()
    assert {a: held(b) for a, b in after.items()} == {
        renamed(a): held(b) for a, b in before.items()
    }
    facts = {"id": expected, "name": body.get("name", "Savings"), "bank": bank}
    assert after[expected] == account == {**before[SAVINGS], **facts}
    assert app.register(expected, "USD") == register

    # The old name is gone, the names that look like it are not, and every other line,
    # comment and column is as it was.
    wanted = files_named(expected, bank)
    now = books.files()
    entries = "".join(
        text for file, text in sorted(now.items()) if file.startswith("transactions/")
    )

    def lines(text: str) -> list[object]:
        # Where the new name is, columns may move and tags may change places. hledger has
        # already shown that there is enough space after the name.
        def compared(line: str) -> object:
            if line.startswith(f"account {expected} "):
                name, _, tags = line.partition(";")
                return name.strip(), sorted(tag.strip() for tag in tags.split(","))
            return " ".join(line.split()) if expected in line else line

        return [compared(line) for line in text.splitlines() if line.strip()]

    assert lines(now["accounts.journal"]) == lines(wanted["accounts"])
    assert lines(now["budget.journal"]) == lines(wanted["budget"])
    assert lines(entries) == lines(wanted["entries"])

    # It is one change, and undoing it restores the files exactly.
    assert app.gained(changes) == 1
    renaming = app.changes()[0]
    assert f"-account {SAVINGS}" in renaming["diff"]
    assert f"+account {expected}" in renaming["diff"]
    app.undo(renaming["id"])
    assert books.files() == files
    assert app.accounts() == before


def test_taking_the_bank_away_and_giving_one(app: App, books: Folder) -> None:
    filled_for_rename(books)
    app.send("PATCH", "/api/account", {"name": "Pot"}, id=SAVINGS)

    account = app.send(
        "PATCH", "/api/account", {"bank": None}, id="Assets:Ally Bank:Pot"
    )
    assert (account["id"], account["bank"]) == ("Assets:Pot", None)
    assert "Assets:Pot:Goals" in books.declared()
    # The old address is no longer an account.
    app.refused("PATCH", "/api/account", {"last4": "1"}, status=404, id=SAVINGS)

    account = app.send("PATCH", "/api/account", {"bank": "Chase"}, id="Assets:Pot")
    assert (account["id"], account["bank"]) == ("Assets:Chase:Pot", "Chase")
    assert held(account) == {"USD": Decimal("602.50"), "VTI": Decimal(1)}


def test_a_debt_stays_a_debt_when_renamed(app: App, books: Folder) -> None:
    books.fill(accounts=ASSETS)
    body = {"name": "Card", "bank": "Ally Bank", "kind": "credit_card"}
    app.send("POST", "/api/accounts", body)
    app.update(CARD, asset="USD", quantity="-450.25")

    account = app.send(
        "PATCH", "/api/account", {"name": "Blue card", "bank": "Chase"}, id=CARD
    )

    assert account["id"] == "Liabilities:Chase:Blue card"
    assert total(account) == (Decimal("-450.25"), [])
    assert books.balance("Liabilities:Chase:Blue card") == {"USD": Decimal("-450.25")}


def test_a_rename_never_merges_two_accounts(app: App, books: Folder) -> None:
    filled_for_rename(books)

    taken = ({"name": "Savings Joint"}, {"name": "savings JOINT"})
    for body in (*taken, {"bank": "Ally Bank Two"}):
        app.refused("PATCH", "/api/account", body, status=409, id=SAVINGS)

    # Its own name isn't taken, and saving without a change records none.
    before = app.changes()
    app.send("PATCH", "/api/account", {"name": "Savings"}, id=SAVINGS)
    assert app.changes() == before

    # Nor is it taken with other capitals.
    balances = books.balances()
    renamed = app.send("PATCH", "/api/account", {"name": "SAVINGS"}, id=SAVINGS)
    capitals = "Assets:Ally Bank:SAVINGS"
    assert (renamed["id"], renamed["name"]) == (capitals, "SAVINGS")
    assert SAVINGS not in app.accounts()
    assert books.balances() == {
        capitals + name.removeprefix(SAVINGS)
        if name in (SAVINGS, f"{SAVINGS}:Goals")
        else name: amounts
        for name, amounts in balances.items()
    }


def test_a_name_that_mixes_accounts_with_and_without_a_bank_is_refused(
    app: App, books: Folder
) -> None:
    """hledger would take the bank's accounts for parts of the one with its name."""
    books.fill(
        accounts=f"{ASSETS}account {CHECKING}  ; bank:Ally Bank\n"
        "account Assets:Wallet\naccount Assets:Chase:Main  ; bank:Chase\n"
    )
    new = {"name": "New", "kind": "other"}

    for name in ("Ally Bank", "ally bank"):
        app.refused("POST", "/api/accounts", {**new, "name": name})
        app.refused("PATCH", "/api/account", {"name": name}, id="Assets:Wallet")
    for bank in ("Wallet", "wallet"):
        app.refused("POST", "/api/accounts", {**new, "bank": bank})
        app.refused("PATCH", "/api/account", {"bank": bank}, id="Assets:Chase:Main")


def test_an_account_and_a_bank_with_the_same_name(app: App, books: Folder) -> None:
    """Someone who writes them by hand can have both."""
    books.fill(
        accounts=f"{ASSETS}account Assets:Ally Bank\naccount Assets:Ally Bank:Box\n"
        f"account {CHECKING}  ; bank:Ally Bank\naccount {CHECKING}:Holiday\n"
        "account Equity:Start\n",
        entries=f"""\
{books.day(-9)} Start
    Assets:Ally Bank  1 USD
    Assets:Ally Bank:Box  2 USD
    {CHECKING}  3 USD
    {CHECKING}:Holiday  4 USD
    Equity:Start
""",
    )
    bank = app.account(CHECKING)

    account = app.send("PATCH", "/api/account", {"name": "Cash"}, id="Assets:Ally Bank")

    assert (account["id"], account["bank"]) == ("Assets:Cash", None)
    assert app.account(CHECKING) == bank
    assert books.balances("^Assets") == {
        "Assets:Cash": {"USD": Decimal(1)},
        "Assets:Cash:Box": {"USD": Decimal(2)},
        CHECKING: {"USD": Decimal(3)},
        f"{CHECKING}:Holiday": {"USD": Decimal(4)},
    }


def test_an_account_declared_on_two_lines_is_renamed_on_both(
    app: App, books: Folder
) -> None:
    books.fill(
        accounts=f"{ASSETS}account {SAVINGS}  ; kind:savings, bank:Ally Bank\n"
        f"account Equity:Start\naccount {SAVINGS}  ; bank:Ally Bank, last4:1234\n",
        entries=f"{books.day(-9)} Start\n    {SAVINGS}  10 USD\n    Equity:Start",
    )
    before = app.account(SAVINGS)

    body = {"name": "Pot", "bank": "Chase"}
    account = app.send("PATCH", "/api/account", body, id=SAVINGS)

    assert account == {**before, **body, "id": "Assets:Chase:Pot"}
    assert app.accounts() == {"Assets:Chase:Pot": account}
    assert app.get("/api/book")["banks"] == ["Chase"]
    assert books.declared("tag:^bank$=^Chase$") == ["Assets:Chase:Pot"]
    assert "Ally Bank" not in books.text("accounts.journal")


@pytest.mark.parametrize(
    "alias", ["alias Assets:Ally Bank:Pot = {JOINT}", "alias Pocket = {SAVINGS}"]
)
def test_a_rename_with_an_alias_in_the_way_is_refused(
    app: App, books: Folder, alias: str
) -> None:
    """The money would land in the account that the alias names, or stay in the old one."""
    books.fill(
        accounts=f"{ASSETS}account {SAVINGS}  ; bank:Ally Bank\n"
        f"account {JOINT}  ; bank:Ally Bank\naccount Equity:Start\n"
    )
    alias = alias.format(JOINT=JOINT, SAVINGS=SAVINGS)
    books.append(
        f"transactions/{books.day()[:4]}.journal",
        f"""\
{alias}

{books.day()} Start
    {SAVINGS}  10 USD
    {JOINT}  20 USD
    {"Pocket" if "Pocket" in alias else SAVINGS}  5 USD
    Equity:Start
""",
    )
    books.append("budget.journal", f"account {SAVINGS}\n")  # by hand, a second time
    balances = books.balances("^Assets")
    assert balances == {SAVINGS: {"USD": Decimal(15)}, JOINT: {"USD": Decimal(20)}}

    app.refused("PATCH", "/api/account", {"name": "Pot"}, id=SAVINGS)

    assert books.balances("^Assets") == balances


def test_adding_an_account_with_an_alias_in_the_way_is_refused(
    app: App, books: Folder
) -> None:
    """hledger would take the new account for the one that the alias names."""
    books.fill(accounts=f"{ASSETS}account {CHECKING}  ; bank:Ally Bank\n")
    books.append("accounts.journal", f"alias {SAVINGS} = {CHECKING}\n")
    body = {"name": "Savings", "bank": "Ally Bank", "kind": "savings"}

    app.refused("POST", "/api/accounts", body)

    app.send("POST", "/api/accounts", {**body, "name": "Pot"})
    assert set(app.accounts()) == {CHECKING, "Assets:Ally Bank:Pot"}


def test_what_an_account_above_decides_is_not_changed_below(
    app: App, books: Folder
) -> None:
    """hledger gives an account the tags of the ones above it."""
    below = f"{SAVINGS}:Goals"
    books.fill(
        accounts=f"{ASSETS}account {below}\n"
        f"account {SAVINGS}  ; bank:Ally Bank, everyday:, closed:2024-03-01, last4:12\n"
    )
    before = app.account(below)
    assert (before["everyday"], before["closed"]) == (True, "2024-03-01")

    for body in ({"everyday": False}, {"closed": None}, {"last4": None}):
        app.refused("PATCH", "/api/account", body, id=below)

    # What it can say for itself still works.
    account = app.send("PATCH", "/api/account", {"last4": "34"}, id=below)
    assert account == {**before, "last4": "34"}


# Each would end the line, start a comment, end the name, or make another level.
BREAKS_A_NAME = ["", "  ", "a\nb", "a\r\nb", "a\rb", "a;b", "a ; b", "a  b", "a:b"]
BREAKS_A_BANK = ["a\nb", "a\rb", "a;b", "a  b", "a:b", "a,b", "Ally, everyday"]
BREAKS_DIGITS = ["1\n2", "1\r2", "1;2", "1  2", "1,2"]
TOO_LONG = [("name", "n" * 121), ("bank", "b" * 121), ("last4", "1" * 17)]


def test_names_that_would_break_the_file_are_refused(app: App, books: Folder) -> None:
    books.fill(
        accounts=f"{ASSETS}account {CHECKING}  ; kind:checking, bank:Ally Bank\n"
        "account Equity:Start\n",
        entries=f"{books.day(-9)} Start\n    {CHECKING}  10 USD\n    Equity:Start",
    )
    cases = [
        *(("name", text) for text in BREAKS_A_NAME),
        *(("bank", text) for text in BREAKS_A_BANK),
        *(("last4", text) for text in BREAKS_DIGITS),
        ("name", "x\naccount Assets:Sneaked in"),
        ("bank", "x\n\ninclude /etc/hosts"),
        *TOO_LONG,
        ("surprise", "a field the app doesn't know"),
    ]

    for field, text in cases:
        body = {"name": "New", "bank": "Chase", "last4": "1", "kind": "other"}
        app.refused("POST", "/api/accounts", {**body, field: text}, status=422)
        app.refused("PATCH", "/api/account", {field: text}, status=422, id=CHECKING)

    assert list(app.accounts()) == [CHECKING]

    # The longest that fit.
    longest = {field: text[1:] for field, text in TOO_LONG}
    account = app.send("POST", "/api/accounts", {**longest, "kind": "other"})
    assert {field: account[field] for field in longest} == longest


def test_assets_that_would_break_the_file_are_refused(app: App, books: Folder) -> None:
    books.fill(accounts=f"{ASSETS}account {CHECKING}\n")
    update = {"quantity": "1", "price": "2", "date": books.day()}

    for symbol in ("", 'V"TI', "VT;I", "VT\nI", "X\naccount Assets:Sneaked in"):
        body = {**update, "asset": symbol}
        app.refused("POST", "/api/account/updates", body, id=CHECKING)
    for name in ("A\nB", "A;B", "A  B", "Gold, main:", "A\naccount Assets:Sneaked in"):
        body = {**update, "asset": "GOLD", "asset_name": name}
        app.refused("POST", "/api/account/updates", body, status=422, id=CHECKING)

    body = {**update, "asset": "GOLD", "asset_name": "Gold: one ounce"}
    app.update(CHECKING, **body)
    names = {a["symbol"]: a["name"] for a in app.get("/api/book")["assets"]}
    assert names["GOLD"] == "Gold: one ounce"
    assert app.get("/api/book")["main"] == "USD"


def test_unusual_names_work_everywhere(app: App, books: Folder) -> None:
    """Names with characters that mean something in a search, and ones that start the same."""
    books.fill(accounts=ASSETS)
    names = [
        *("Savings (joint)", "C++ [old] fund?", "50/50", "Day.to$day", "Dayxto$day"),
        *("jar", "jar 2", "Für später, 日本", "* star", "a|b", "-e 2020"),
    ]

    ids = {}
    for position, name in enumerate(names, start=1):
        body = {"name": name, "bank": "Müller & Söhne (Köln)", "kind": "other"}
        account = app.send("POST", "/api/accounts", body)
        assert (account["name"], account["bank"]) == (name, body["bank"])
        assert account["id"] == f"Assets:{body['bank']}:{name}"
        ids[name] = account["id"]
        app.update(account["id"], asset="USD", quantity=str(position))

    accounts = app.accounts()
    for position, name in enumerate(names, start=1):
        amounts = {"USD": Decimal(position)}
        assert held(accounts[ids[name]]) == held(app.account(ids[name])) == amounts
        assert books.balance(ids[name]) == amounts
        [entry] = app.register(ids[name], "USD")["entries"]
        assert number(entry["change"]) == number(entry["balance"]) == position

    # Renaming one leaves the ones that a careless search would also find.
    renamed = app.send("PATCH", "/api/account", {"name": r"\1 & \g<0>"}, id=ids["jar"])
    assert renamed["name"] == r"\1 & \g<0>"
    app.send("PATCH", "/api/account", {"name": "Elsewhere"}, id=ids["Day.to$day"])
    expected = {name: Decimal(n) for n, name in enumerate(names, start=1)}
    expected[r"\1 & \g<0>"] = expected.pop("jar")
    expected["Elsewhere"] = expected.pop("Day.to$day")
    assert {a["name"]: held(a)["USD"] for a in app.accounts().values()} == expected


def test_an_asset_with_an_odd_symbol(app: App, books: Folder) -> None:
    """Fidelity calls its cash SPAXX**. It works, or it's refused and nothing has changed."""
    books.fill(accounts=ASSETS)
    body = {"name": "Brokerage", "bank": "Fidelity", "kind": "investments"}
    account_id = app.send("POST", "/api/accounts", body)["id"]
    app.update(account_id, asset="USD", quantity="10")
    update = {
        "asset": "SPAXX**",
        "quantity": "2400.123456",
        "price": "1",
        "date": books.day(),
    }

    response = app.client.post(
        "/api/account/updates", json=update, params={"id": account_id}
    )

    expected = {"USD": Decimal(10)}
    if response.is_success:
        expected["SPAXX**"] = Decimal("2400.123456")
    else:
        assert response.status_code == 422, response.text
        app.refused("POST", "/api/account/updates", update, id=account_id)
        assert "SPAXX**" in response.json()["detail"]
        assert "expression" not in response.json()["detail"]  # that's about a search
    assert books.balance(account_id) == expected

    # Every page still answers.
    assert held(app.account(account_id)) == expected
    assert held(app.accounts()[account_id]) == expected
    assert total(app.get("/api/accounts")) == (sum(expected.values()), [])
    for asset, quantity in expected.items():
        [entry] = app.register(account_id, asset)["entries"]
        assert number(entry["balance"]) == quantity
        assert "to_review" in app.transactions(q=f"{asset}")
    symbols = {asset["symbol"] for asset in app.get("/api/book")["assets"]}
    assert ("SPAXX**" in symbols) is response.is_success
    for path in ("/api/transactions", "/api/categories", "/api/history"):
        app.get(path)
    assert app.get("/api/connections") == {
        "connections": [],
        "plaid": {"ready": False, "sandbox": True, "waiting": False},
    }
    app.update(account_id, asset="USD", quantity="20")
