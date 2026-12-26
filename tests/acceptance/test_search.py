"""Finding transactions, compared with what hledger finds in the same books."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .driver import ASSETS, App, Folder

CHECKING = "Assets:Ally Bank:Checking"
SAVINGS = "Assets:Ally Bank:Savings"
BROKERAGE = "Assets:Vanguard:Brokerage"
CARD = "Liabilities:Chase:Card"
FOOD = "Expenses:Food"
GROCERIES = "Expenses:Food:Groceries"


TO_REVIEW = {"milk", "mcdonalds", "sorted", "next"}


def start(books: Folder) -> list[str]:
    """Returns the ids, newest first."""
    today = date.fromisoformat(books.day())
    last_month = today.replace(day=1) - timedelta(days=3)
    books.fill(
        accounts=f"""\
{ASSETS}
account {CHECKING}  ; kind:checking, bank:Ally Bank, everyday:
account {SAVINGS}  ; kind:savings, bank:Ally Bank, everyday:
account {BROKERAGE}  ; kind:investments, bank:Vanguard
account {CARD}  ; kind:credit_card, bank:Chase, everyday:
account {FOOD}
account {GROCERIES}
account Expenses:Gifts
account Expenses:Seafood
account Income:Salary
account Equity:Start
""",
        entries=f"""\
{books.day(-200)} * Opening  ; id:opening
    {CHECKING}  9,000 USD
    Equity:Start

{last_month} * Whole Foods | Weekly shop  ; id:whole
    {GROCERIES}  80 USD
    {CARD}

{books.day(-150)} ! Whole Milk Dairy  ; id:milk, trip:lisbon
    {FOOD}  4 USD
    {CHECKING}

{books.day(-149)} ! McDonald's  ; id:mcdonalds
    {FOOD}  9 USD
    {CARD}

{books.day(-148)} McDonald Hardware  ; id:hardware
    Expenses:Seafood  700 USD
    {CARD}

{books.day(-147)} * Salt and Pepper | dinner, not lunch  ; id:salt
    {FOOD}  500 USD
    {CHECKING}

{books.day(-146)} * Pepper or Salt  ; id:pepper
    Expenses:Seafood  500.01 USD
    {CHECKING}

{books.day(-145)} * Amazon (US)  ; id:amazon
    {GROCERIES}  20 USD
    {CARD}

{books.day(-144)} * Café Müller | @home, -5 off  ; id:cafe
    {FOOD}  3 USD
    {CARD}

{books.day(-143)} * Buy | with what Whole Foods refunded  ; id:buy
    {BROKERAGE}  2 VTI @@ 600 USD
    {CHECKING}  -600 USD

{books.day(-142)} * Salary  ; id:salary
    {CHECKING}  3,000 USD
    Income:Salary

{books.day(-141)} * Set aside  ; id:move
    {SAVINGS}  50 USD
    {CHECKING}

{books.day(-140)} ! Sort out  ; id:sorted
    Expenses:Gifts  6 USD
    {FOOD}

{books.day(1)} ! Whole Foods  ; id:next
    {GROCERIES}  70 USD
    {CARD}
""",
    )
    newest_first = sorted(books.entries(), key=lambda e: e["tdate"], reverse=True)
    return [dict(entry["ttags"])["id"] for entry in newest_first]


def found(app: App, q: str) -> list[str]:
    page: dict[str, Any] = app.transactions(q=q)
    ids = [t["id"] for t in page["transactions"]]
    assert page["next"] is None
    assert page["to_review"] == len(TO_REVIEW), (
        "it counts all of them, whatever was searched"
    )
    assert page["to_review_found"] == len(TO_REVIEW & set(ids)), q
    return ids


def word(text: str) -> str:
    """What a plain word means, for hledger's own language."""
    return f'(desc:"{text}" or acct:"{text}")'


def test_plain_words(app: App, books: Folder) -> None:
    order = start(books)
    everything = set(order)

    for q, words, expected in (
        ("MÜLLER", ["müller"], {"cafe"}),  # payee
        ("weekly", ["weekly"], {"whole"}),  # note
        ("savings", ["savings"], {"move"}),  # account
        ("salary", ["salary"], {"salary"}),  # category
        ("gifts", ["gifts"], {"sorted"}),  # touches no own account
        # Part of a word, in the payee or in a category.
        ("food", ["food"], everything - {"opening", "salary", "move"}),
        ("mcdonald", ["mcdonald"], {"mcdonalds", "hardware"}),
        ("mcdonald's", ["mcdonald's"], {"mcdonalds"}),
        # All of them have to match, each of them anywhere.
        ("whole foods", ["whole", "foods"], {"whole", "next", "buy"}),
        ("foods whole", ["whole", "foods"], {"whole", "next", "buy"}),
        ("whole groceries card", ["whole", "groceries", "card"], {"whole", "next"}),
        ("checking savings", ["checking", "savings"], {"move"}),
        ("whole savings", ["whole", "savings"], set()),
        # Together, and in this order.
        ('"whole foods"', ["whole foods"], {"whole", "next", "buy"}),
        ('"foods whole"', ["foods whole"], set()),
        ("'milk dairy' checking", ["milk dairy", "checking"], {"milk"}),
        # Words that mean something in hledger's language.
        ("salt and pepper", ["salt", "and", "pepper"], {"salt"}),
        ("pepper or", ["pepper", "or"], {"pepper"}),
        ("not lunch", ["not", "lunch"], {"salt"}),
        # Not one of hledger's prefixes.
        (GROCERIES, [GROCERIES], {"whole", "amazon", "next"}),
        ("", [], everything),
        ("   ", [], everything),
    ):
        assert found(app, q) == [i for i in order if i in expected], q
        terms = ["expr:" + " and ".join(word(w) for w in words)] if words else []
        assert set(books.ids(*terms)) == expected, q

    assert found(app, "amazon (us)") == ["amazon"]


def test_words_left_out(app: App, books: Folder) -> None:
    order = start(books)

    for q in (
        *("müller", "weekly", "savings", "salary", "gifts", "food", "mcdonald's"),
        *('"whole foods"', "amazon", "(us)", "nowhere"),
    ):
        having = found(app, q)
        without = [i for i in order if i not in having]
        assert found(app, f"not:{q}") == without, q
    assert found(app, "not:nowhere") == order
    assert "amazon" not in found(app, "not:amazon")

    # With other terms, each of which has to match.
    assert found(app, "whole not:foods") == ["milk"]
    assert found(app, "status:! not:whole") == ["sorted", "mcdonalds"]
    assert found(app, "not:whole not:food") == ["move", "salary", "opening"]


def test_special_characters_are_taken_literally(app: App, books: Folder) -> None:
    payees = {
        "deal": "Deal for $5.00",
        "flat": "Flat 5900",
        "cpp": "C++ course",
        "cinema": "Cinema",
        "us": "Shop (US)",
        "bus": "Bus (USA)",
        "star": "Sta*r",
        "staar": "Staar",
        "sale": "[Sale] A.B",
        "apb": "Apb",
        "path": "AC\\DC",
        "xacxdc": "ACxDC",
        "hat": "^Hat?",
    }
    books.fill(
        accounts=f"{ASSETS}account {CARD}\naccount {FOOD}\naccount Expenses:C++ books\n",
        entries="\n\n".join(
            f"{books.day(-n)} {payee}  ; id:{entry_id}\n    {FOOD}  1 USD\n    {CARD}"
            for n, (entry_id, payee) in enumerate(payees.items())
        )
        + f"\n\n{books.day(-20)} Stroustrup  ; id:book\n"
        f"    Expenses:C++ books  1 USD\n    {CARD}",
    )
    order = [*payees, "book"]

    for q, expected in (
        ("$5.00", ["deal"]),
        ("5.00", ["deal"]),
        ("c++", ["cpp", "book"]),
        ("(us)", ["us"]),
        ("(us", ["us", "bus"]),
        ("a*r", ["star"]),
        ("[sale]", ["sale"]),
        ("a.b", ["sale"]),
        ("c\\d", ["path"]),
        ("^hat?", ["hat"]),
        ('"shop (us)"', ["us"]),
        ("$5.00 c++", []),
    ):
        page = app.transactions(q=q)
        assert [t["id"] for t in page["transactions"]] == expected, q
        if " " not in q:
            page = app.transactions(q=f"not:{q}")
            without = [i for i in order if i not in expected]
            assert [t["id"] for t in page["transactions"]] == without, q

    # A pattern can still be asked for.
    assert set(books.ids("desc:5.00")) == {"deal", "flat"}
    page = app.transactions(q="desc:5.00")
    assert [t["id"] for t in page["transactions"]] == ["deal", "flat"]


def test_hledgers_own_terms(app: App, books: Folder) -> None:
    order = start(books)
    everything = set(order)
    last_month = set(books.ids("date:lastmonth"))
    assert "whole" in last_month
    days = f"date:{books.day(-149)}..{books.day(-147)}"

    for q, terms, expected in (
        ("amt:>500", ["amt:>500"], {"opening", "hardware", "pepper", "buy", "salary"}),
        ("date:lastmonth", ["date:lastmonth"], last_month),
        (days, [days], {"mcdonalds", "hardware"}),
        ("cur:VTI", ["cur:VTI"], {"buy"}),
        ("status:!", ["status:!"], TO_REVIEW),
        ("status:", ["status:"], {"hardware"}),
        ("tag:trip", ["tag:trip"], {"milk"}),
        ("payee:whole", ["payee:whole"], {"whole", "milk", "next"}),
        ("desc:mcdonald's", ["desc:mcdonald's"], {"mcdonalds"}),
        ("desc:'whole foods'", ["desc:whole foods"], {"whole", "next", "buy"}),
        # A link from an account, and from a category that others contain.
        (f'acct:"^{SAVINGS}$"', [f"acct:^{SAVINGS}$"], {"move"}),
        (
            *(f"acct:^{FOOD}$", [f"acct:^{FOOD}$"]),
            {"milk", "mcdonalds", "salt", "cafe", "sorted"},
        ),
        # About whole transactions, not about each of their lines.
        ("not:acct:food", ["not:acct:food"], {"opening", "buy", "salary", "move"}),
        ("not:groceries", ["not:groceries"], everything - {"whole", "amazon", "next"}),
        # hledger wants one of these to match, as they're about the same thing.
        (
            *("desc:dairy desc:amazon", ["desc:dairy", "desc:amazon"]),
            {"milk", "amazon"},
        ),
        # With plain words.
        ("whole status:!", ["status:!", f"expr:{word('whole')}"], {"milk", "next"}),
        (
            *("checking amt:>500", ["amt:>500", f"expr:{word('checking')}"]),
            {"opening", "pepper", "buy", "salary"},
        ),
        ("whole not:desc:foods", ["desc:whole", "not:desc:foods"], {"milk"}),
        (
            "card desc:dairy desc:amazon",
            ["card", "desc:dairy", "desc:amazon"],
            {"amazon"},
        ),
    ):
        answer = set(books.ids(*terms))
        assert found(app, q) == [i for i in order if i in answer], q
        assert answer == expected, q


def test_what_hledger_does_not_understand(
    app: App, books: Folder, tmp_path: Path
) -> None:
    start(books)

    def refused(q: str) -> None:
        response = app.client.get("/api/transactions", params={"q": q})
        assert response.status_code == 422, f"{q}: {response.text}"
        detail = response.json()["detail"]
        assert isinstance(detail, str) and detail.strip()
        assert str(books.path) not in detail

    for q in ("date:sometime", "amt:lots", "desc:(us", "whole date:sometime"):
        refused(q)
    refused('"whole foods')  # a quote without an end

    # Text that hledger could take for something other than a search either finds what
    # has it, or is refused.
    options = tmp_path / "options"
    options.write_text("desc:dairy\n", encoding="utf-8")
    report = tmp_path / "report"
    for q, expected in (
        ("@home", {"cafe"}),
        ("-5", {"cafe"}),
        (f"@{options}", set[str]()),
        (f"--output-file={report}", set[str]()),
        ("--help", set[str]()),
    ):
        response = app.client.get("/api/transactions", params={"q": q})
        if response.is_success:
            assert set(found(app, q)) == expected, q
        else:
            refused(q)
    assert not report.exists()
