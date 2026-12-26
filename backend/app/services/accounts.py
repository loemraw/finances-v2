"""Adding, changing and updating accounts. Each function is one entry in the books' history."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from ..books import (
    Books,
    Draft,
    exactly,
    month_number,
    parse_report,
    quantity,
    table,
    without_lot,
)
from ..money import grouped, plain
from ..schemas import (
    AccountCreateIn,
    AccountOut,
    AccountUpdateIn,
    BookOut,
    HoldingUpdateIn,
    HoldingUpdateOut,
    Kind,
    MainAssetIn,
)
from .budget import has_target
from .errors import ConflictError, DomainValidationError, NotFoundError
from .overview import (
    NO_ACCOUNT,
    UNEXPLAINED,
    Identity,
    Overview,
    foresee,
    identities,
    is_owned,
    main_asset,
    titled,
)
from .tally import Places

_OWED_KINDS = (Kind.CREDIT_CARD, Kind.LOAN)
_EVERYDAY_KINDS = (Kind.CHECKING, Kind.SAVINGS, Kind.CREDIT_CARD)
_BREAKING_RE = re.compile(r"[;\x00-\x1f\x7f-\x9f\u2028\u2029]|\s{2}|(?! )\s|^\s|\s$")
_MONEY_DECIMALS = 2
_OTHER_DECIMALS = 4


def choose_main_asset(books: Books, body: MainAssetIn) -> BookOut:
    with books.write("Choose the main asset") as draft:
        if main_asset(draft.assets()) is not None:
            raise ConflictError("There's already a main asset.")
        symbol = _known_asset(draft, body.symbol) or _checked(body.symbol.upper(), "The code")
        draft.message = f"Make {symbol} the main asset"
        draft.declare_asset(symbol, decimals=_MONEY_DECIMALS)
        name = {"name": _checked(body.name, "The name", in_tag=True)} if body.name else {}
        draft.tag_asset(symbol, {"main": "", **name})
        answer = foresee(draft, lambda overview: overview.book)
    return answer()


def create_account(books: Books, body: AccountCreateIn) -> AccountOut:
    name = _checked(body.name, "The name", colon=False)
    with books.write("Add an account") as draft:
        accounts = _accounts(draft)
        bank = _bank(body.bank, accounts.values())
        root = "Liabilities" if body.kind in _OWED_KINDS else "Assets"
        account_id = ":".join([root, *([bank] if bank else []), name])
        _refuse_if_taken(account_id, name, bank, accounts.values())
        draft.message = f"Add {titled(name, bank)}"
        draft.declare_account(account_id)
        tags = {
            "kind": body.kind.value,
            "bank": bank,
            "last4": _last4(body.last4),
            "everyday": "" if body.kind in _EVERYDAY_KINDS else None,
        }
        draft.tag_account(account_id, tags)

        def judge(answers: list[str]) -> None:
            if account_id not in answers[0].splitlines():
                raise _renamed(account_id)

        draft.confirm(["accounts", "--declared"], judge=judge)
        answer = foresee(draft, lambda overview: overview.account(account_id))
    return answer()


def change_account(books: Books, account_id: str, body: AccountUpdateIn) -> AccountOut:
    given = body.model_fields_set
    with books.write("Change an account") as draft:
        accounts = _accounts(draft)
        account = _find(accounts, account_id)
        others = [other for other in accounts.values() if other is not account]
        name, bank = account.name, account.bank
        if "name" in given and body.name != name:
            # An account under another one keeps the name of the one above it.
            above = name.rpartition(":")[0]
            below = (body.name or "").removeprefix(f"{above}:") if above else body.name or ""
            _checked(below, "The name", colon=False)
            name = f"{above}:{below}" if above and below != body.name else below
        if "bank" in given:
            bank = _bank(body.bank, others)

        new_id = account_id
        if (name, bank) != (account.name, account.bank):
            root, *rest = account_id.split(":")
            keeps_bank = bank == account.bank
            bank_part = rest[:1] if account.has_bank_in_id else []
            if not keeps_bank:
                # The bank may be the first level already, only not in the tag.
                bank_part = [bank] if bank and not name.startswith(f"{bank}:") else []
            new_id = ":".join([root, *bank_part, name])
        if new_id != account_id:
            keep = _apart(account, others)
            stay = [other for other in others if not _is_under(other.id, account_id, keep)]
            _refuse_if_taken(new_id, name, bank, stay)
            draft.rename_account(account_id, new_id, keep=keep)

        tags: dict[str, str | None] = {}
        if bank != account.bank:
            tags["bank"] = bank
        if "last4" in given:
            tags["last4"] = _last4(body.last4)
        if "everyday" in given:
            tags["everyday"] = "" if body.everyday else None
        if "budget_under" in given:
            tags["budget"] = _budget_under(draft, account, new_id, body)
        if "closed" in given:
            tags["closed"] = str(body.closed) if body.closed else None
        if tags:
            draft.tag_account(new_id, tags)
        if body.everyday and "budget" in draft.accounts().get(new_id, {}):
            draft.tag_account(new_id, {"budget": None})

        changed = identities([new_id], draft.accounts())[new_id]
        if any(changed.tags.get(tag) != value for tag, value in tags.items()):
            raise ConflictError(
                f"An account above {account.title} says this for all under it. Change it there."
            )
        draft.message = _describe_change(account, changed)
        answer = foresee(draft, lambda overview: overview.account(new_id))
    return answer()


def _budget_under(
    draft: Draft, account: Identity, new_id: str, body: AccountUpdateIn
) -> str | None:
    """The category to show an account under in the budget, once it's known to be fine."""
    category = body.budget_under
    if category is None:
        return None
    title = account.title
    if account.is_everyday if body.everyday is None else body.everyday:
        raise DomainValidationError(
            f"{title} is an everyday account, so the budget doesn't show it anywhere."
        )
    if category not in Places(draft.names().accounts, draft.accounts()).categories:
        raise DomainValidationError("There's no category of that name.")
    if "," in category:
        raise DomainValidationError(
            f"Nothing can be shown under {category.partition(':')[2].replace(':', ': ')}, because "
            "its name has a comma. The books keep the category in a tag, which ends at one."
        )
    today = date.today()
    if has_target(draft.rules(), new_id, month_number(f"{today:%Y-%m}")):
        raise ConflictError(
            f"{title} has a target of its own. Remove it before showing the account under a "
            "category."
        )
    return category


def record_update(books: Books, account_id: str, body: HoldingUpdateIn) -> HoldingUpdateOut:
    """Record what an account holds of an asset on a day, what one is worth, or both."""
    if body.quantity is None and body.price is None:
        raise DomainValidationError("Say how much there is, what one is worth, or both.")
    # Tomorrow has begun in some browsers before it does on the server. It counts from then on.
    if body.date > date.today() + timedelta(days=1):
        raise DomainValidationError("Choose a date that isn't in the future.")
    note = _checked(re.sub(" +", " ", body.note), "The note") if body.note else None
    held = None if body.quantity is None else Decimal(body.quantity)
    price = None if body.price is None else Decimal(body.price)

    with books.write("Update") as draft:
        account = _find(_accounts(draft), account_id)
        if account.closed is not None:
            raise ConflictError("This account is archived. Unarchive it first.")
        main = main_asset(draft.assets())
        asset = _known_asset(draft, body.asset)
        if asset is None:
            asset = _checked(body.asset, "The asset")
            digits = _decimals(body.quantity)
            draft.declare_asset(asset, decimals=max(digits, _OTHER_DECIMALS))
            if body.asset_name:
                name = _checked(body.asset_name, "The asset's name", in_tag=True)
                draft.tag_asset(asset, {"name": name})
        questions: list[_Question] = []
        if held is not None:
            draft.declare_account(UNEXPLAINED)
            entry_id = draft.add(
                f"{body.date} Update{f': {note}' if note else ''}\n"
                f"    {account_id}    = {draft.amount(held, asset)}\n"
                f"    {UNEXPLAINED}"
            )
            questions.append(_read_quantity(entry_id, account_id, held, asset))
        if price is not None:
            if main is None:
                raise DomainValidationError("Choose your main asset first. Prices are given in it.")
            if asset == main:
                raise DomainValidationError(f"{asset} is the main asset, so it has no price.")
            draft.set_price(body.date, asset, price, unit=main)
            questions.append(_read_price(body.date, price, asset, main))
        _confirm(draft, questions)

        def shown(number: Decimal, asset: str) -> str:
            return grouped(number, draft.decimals().get(asset, 0))

        worth = f"{shown(price, main)} {main}" if price is not None and main else None
        if held is None:
            draft.message = f"Set the price of {asset} to {worth}{f': {note}' if note else ''}"
        else:
            draft.message = f"Update {asset} in {account.title} to {shown(held, asset)}"
            if worth:
                draft.message += f", at {worth} each"

        def describe(overview: Overview) -> HoldingUpdateOut:
            day = str(body.date)
            moved = held is not None and overview.last_moved.get((account_id, asset), "") > day
            priced = price is not None and any(
                known.symbol == asset and (known.price_date or "") > day
                for known in overview.book.assets
            )
            return HoldingUpdateOut(account=overview.account(account_id), newer=moved or priced)

        answer = foresee(draft, describe)
    return answer()


@dataclass(frozen=True)
class _Question:
    """Whether hledger reads a figure as it was meant.

    How it reads one depends on how the asset is declared and on `decimal-mark` lines.
    """

    command: list[str]
    judge: Callable[[str], None]
    also: str = ""  # journal text that the question needs besides the books


def _confirm(draft: Draft, questions: list[_Question]) -> None:
    def judge(answers: list[str]) -> None:
        for question, answer in zip(questions, answers, strict=True):
            question.judge(answer)

    also = "".join(question.also for question in questions)
    draft.confirm(*(question.command for question in questions), judge=judge, also=also)


def _read_quantity(entry_id: str, account_id: str, meant: Decimal, asset: str) -> _Question:
    def judge(answer: str) -> None:
        # Nothing is found if main.journal leaves the file out. Then the books refuse the change.
        for entry in parse_report(answer):
            [posting] = [p for p in entry["tpostings"] if p["pbalanceassertion"]]
            said = posting["pbalanceassertion"]["baamount"]
            if without_lot(posting["paccount"]) != account_id:
                raise _renamed(account_id)
            # hledger's JSON stops at 10 decimals.
            if said["acommodity"] != asset or abs(quantity(said) - meant) > Decimal("1e-9"):
                raise _misread(meant, asset)

    return _Question(["print", f"tag:^id$=^{entry_id}$", "-O", "json"], judge)


def _read_price(day: date, meant: Decimal, asset: str, main: str) -> _Question:
    def judge(answer: str) -> None:
        # hledger gives nothing at all as a 0 without an asset.
        said = [(Decimal(row["balance"]), row["commodity"] or main) for row in table(answer)]
        if said != [(meant, main)]:
            raise _misread(meant, main)

    as_table = ["-E", "-N", "-O", "csv", "--layout", "bare", *exactly([main])]
    worth = ["balance", "^One:here$", f"--value={day},{main}", *as_table]
    one = f'{day} One\n  One:here  1 "{asset}"\n  One:elsewhere\n'
    return _Question(worth, judge, also=one)


def _renamed(account_id: str) -> DomainValidationError:
    return DomainValidationError(
        f"hledger reads {account_id} as another account in these books. Look for an `alias` line."
    )


def _misread(meant: Decimal, asset: str) -> DomainValidationError:
    return DomainValidationError(
        f"hledger reads {plain(meant)} {asset} as another number in these books. Look at how "
        f"{asset} is declared in accounts.journal, and at `decimal-mark` lines."
    )


def _accounts(draft: Draft) -> dict[str, Identity]:
    owned = (name for name in draft.names().accounts if is_owned(name))
    return identities(owned, draft.accounts())


def _find(accounts: dict[str, Identity], account_id: str) -> Identity:
    if account_id not in accounts:
        raise NotFoundError(NO_ACCOUNT)
    return accounts[account_id]


def _known_asset(draft: Draft, symbol: str) -> str | None:
    """The asset as the books spell it. hledger's queries make no difference between vti and VTI."""
    symbols = draft.names().assets
    same = [known for known in symbols if known.casefold() == symbol.casefold()]
    return symbol if symbol in same else next(iter(same), None)


def _checked(text: str | None, what: str, *, colon: bool = True, in_tag: bool = False) -> str:
    """Text for a line of the books, once it's known not to break it."""
    if not text:
        raise DomainValidationError(f"{what} can't be empty.")
    refused = [*(["a colon"] if not colon else []), *(["a comma"] if in_tag else [])]
    if _BREAKING_RE.search(text) or (not colon and ":" in text) or (in_tag and "," in text):
        listed = ", ".join([*refused, "a semicolon", "a line break"])
        raise DomainValidationError(f"{what} can't contain {listed} or two spaces in a row.")
    return text


def _bank(typed: str | None, others: Iterable[Identity]) -> str | None:
    """The bank, spelled as other accounts have it. Capitals don't make another bank."""
    if not typed:
        return None
    bank = _checked(typed, "The bank", colon=False, in_tag=True)
    used = [other.bank for other in others if other.bank]
    if bank in used:
        return bank
    return next((known for known in used if known.casefold() == bank.casefold()), bank)


def _last4(typed: str | None) -> str | None:
    return _checked(typed, "The last 4 digits", colon=False, in_tag=True) if typed else None


def _decimals(number: str | None) -> int:
    return len((number or "").partition(".")[2])


def _is_under(account_id: str, above: str, keep: Collection[str] = ()) -> bool:
    """Whether it's under the other account, or under one of the ones to keep apart from it."""
    return account_id.startswith(f"{above}:") and not any(
        account_id == kept or _is_under(account_id, kept) for kept in keep
    )


def _apart(account: Identity, others: Iterable[Identity]) -> list[str]:
    """Accounts that only look as if they were under this one: it has the name of their bank."""
    if account.bank:
        return []
    return [other.id for other in others if other.bank and _is_under(other.id, account.id)]


def _refuse_if_taken(new_id: str, name: str, bank: str | None, others: Iterable[Identity]) -> None:
    """Keep two accounts from having one name, or the tags of one from counting for another."""
    wanted = new_id.casefold()
    for other in others:
        taken = other.id.casefold()
        is_same = (other.name.casefold(), other.bank) == (name.casefold(), bank)
        if is_same or taken == wanted:
            where = f" at {bank}" if bank else " without a bank"
            raise ConflictError(f"There's already an account called {other.name}{where}.")
        if _is_under(taken, wanted):
            raise ConflictError(
                f"{name} is already the name of a bank, so an account without one can't have it."
                if bank is None and other.bank
                else f"There's already an account under that name: {other.name}."
            )
        if _is_under(wanted, taken) and other.bank != bank:
            raise ConflictError(
                f"There's an account called {other.name} without that bank. Rename it first, or "
                "put it at the bank."
            )


def _describe_change(before: Identity, after: Identity) -> str:
    name = before.title
    if before.id != after.id:
        return f"Rename {name} to {after.title}"
    if before.closed is None and after.closed is not None:
        return f"Archive {name}"
    if before.closed is not None and after.closed is None:
        return f"Unarchive {name}"
    return f"Edit {name}"
