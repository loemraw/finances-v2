"""The text of a journal file, split into its entries without losing a byte.

hledger stays the judge of what a journal means: `accept.py` compares every transaction found here
with the ones hledger found, and refuses the files if the two disagree.
"""

from __future__ import annotations

import copy
import re
import uuid
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property

from ..services.errors import DomainValidationError
from .refusals import only_one

ACCOUNTS = "accounts.journal"

# Some Windows editors start a file with it. hledger skips it.
_BYTE_ORDER_MARK = "\ufeff"

_FULL_DATE_RE = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?=[\s=]|$)")
# The part of a transaction's first line in which a semicolon doesn't start a comment.
_BEFORE_COMMENT_RE = re.compile(r"[^\s;]+[^\S\n]*[*!]?[^\S\n]*(?:\([^)\n]*\))?")
# Its date, and the mark after that.
_MARK_RE = re.compile(r"([^\s;*!]+)([^\S\n]*)(?:([*!])([^\S\n]?))?")
_EMPTY_COMMENT_RE = re.compile(r"\s*;\s*?(?=\r?$)")
OTHER_ID = "The id of a transaction can't be changed."
_GIVEN_ID_RE = re.compile(r"(?:  ; |, | )id:[0-9a-f]{12}$")

_PRICE_RE = re.compile(r'P\s+(\S+)(?:\s+\d{1,2}:\S+)?\s+(?:"([^"]*)"|([^\s\d.,;+-]+))')
# An account's name goes on until two spaces, so a single one before a semicolon belongs to it.
_ACCOUNT_RE = re.compile(r"account\s+(.*?)(?:\s{2,}|\t|\s*$)")
_SYMBOL_RE = re.compile(r'"([^"]*)"|([^\s\d.,;+-]+)')
_QUOTED_RE = re.compile(r'"[^"]*"')
_DECLARED_RE = re.compile(r"^(account\s+)(\S.*?)(?=\s{2,}|\t|\s*$)")
# On a posting's line, after a mark such as `!`. A virtual posting has it in brackets.
_POSTED_RE = re.compile(r"^(\s+(?:[*!]\s*)?)([^\s;].*?)(?=\s{2,}|\t|\s*$)")
# The same with all that's in front of the name.
_ACCOUNT_LINE_RE = re.compile(r"\s+(\S.*?)(?=\s{2,}|\t|\s*$)")
_COMMODITY_RE = re.compile(r'commodity\s+(?:[^";]*"([^"]*)"|([^;]*))')


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def decode(content: bytes) -> str:
    """Bytes that aren't UTF-8 survive the way back through `encode`."""
    return content.decode("utf-8", errors="surrogateescape")


def encode(text: str) -> bytes:
    return text.encode("utf-8", errors="surrogateescape")


def writable(text: str) -> str:
    """Text from outside, once it's known to survive being saved as UTF-8."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise DomainValidationError("The text has a character that can't be saved.") from exc
    return text


@dataclass(frozen=True)
class _Tag:
    name: str
    value: str
    line: int
    start: int  # of the value within its line, spaces included
    end: int


def comment_start(header: str) -> int:
    before = _ACCOUNT_RE.match(header) or _BEFORE_COMMENT_RE.match(header)
    return header.find(";", before.end() if before else 0)


def _tags(text: str, *, of_postings: bool = False) -> Iterator[_Tag]:
    """The tags of an entry, read the way hledger does, with or without its postings'."""
    for number, line in enumerate(text.split("\n")):
        if number and not of_postings and not line.lstrip().startswith(";"):
            return
        line = line.rstrip("\r")
        position = (line.find(";") if number else comment_start(line)) + 1
        while position and (colon := line.find(":", position)) >= 0:
            words = line[position:colon]
            if not words or words[-1].isspace():
                position = colon + 1
                continue
            comma = line.find(",", colon)
            end = len(line) if comma < 0 else comma
            value = line[colon + 1 : end].strip()
            yield _Tag(words.split()[-1], value, number, colon + 1, end)
            position = end + 1


def transaction_id(text: str) -> str | None:
    return next((tag.value for tag in _tags(text) if tag.name == "id" and tag.value), None)


def id_in_comment(comment: str) -> str | None:
    """The id in a transaction's comment, as hledger's CSV has it without the semicolons."""
    return transaction_id("0 ;" + comment.replace("\n", "\n;"))


def with_id(text: str, entry_id: str) -> str:
    """The transaction with this id, in place of the one it has or added to its first line."""
    lines = text.split("\n")
    tags = [tag for tag in _tags(text) if tag.name == "id"]
    if tags:
        tag = next((tag for tag in tags if tag.value), tags[0])
        line = lines[tag.line]
        lines[tag.line] = f"{line[: tag.start]}{entry_id}{line[tag.end :]}"
        return "\n".join(lines)
    return with_own_id(text, entry_id)


def with_own_id(text: str, entry_id: str) -> str:
    """The transaction with this id in its first line, before one that a person wrote below it."""
    header, *rest = text.split("\n")
    return "\n".join([_with_comment(header, f"id:{entry_id}"), *rest])


def tags(text: str) -> dict[str, str]:
    """The tags of a directive. Of several with the same name, the first one."""
    found: dict[str, str] = {}
    for tag in _tags(text):
        found.setdefault(tag.name, tag.value)
    return found


def with_tags(text: str, changes: Mapping[str, str | None]) -> str:
    """The directive with these tags. One that's None goes, and all else in it stays."""
    lines = text.split("\n")
    left = dict(changes)
    for tag in reversed([tag for tag in _tags(text) if tag.name in changes]):
        value = left.pop(tag.name, None)
        if value is None:
            _remove(tag, lines)
        else:
            line = lines[tag.line]
            lines[tag.line] = f"{line[: tag.start]}{value}{line[tag.end :]}"
    added = ", ".join(f"{name}:{value}" for name, value in left.items() if value is not None)
    if added:
        lines[0] = _with_comment(lines[0], added)
    return "\n".join(lines)


def _without_id(text: str) -> str:
    """The transaction without its own id. Another one that a person wrote is only a comment."""
    lines = text.split("\n")
    own = next((tag for tag in _tags(text) if tag.name == "id" and tag.value), None)
    if own:
        _remove(own, lines)
    return "\n".join(lines)


def _remove(tag: _Tag, lines: list[str]) -> None:
    line = lines[tag.line]
    before, after = line[: tag.start - len(tag.name) - 1], line[tag.end :]
    if after.startswith(",") and before.rstrip()[-1:] in (";", ","):
        line = before + after[1:].lstrip(" ")
    else:
        line = before.rstrip().removesuffix(",") + after
    lines[tag.line] = line = _EMPTY_COMMENT_RE.sub("", line)
    if tag.line and not line.strip():
        del lines[tag.line]
        if tag.line == len(lines):
            # The end of an entry's last line isn't part of its text.
            lines[-1] = lines[-1].removesuffix("\r")


def _with_comment(line: str, text: str) -> str:
    """The first line of an entry with this at the end of its comment."""
    header = line.rstrip()
    ending = "\r" if line.endswith("\r") else ""
    start = comment_start(header)
    separator = "  ; "
    if start >= 0:
        # After a comma, an existing tag keeps its value.
        separator = ", " if header[start + 1 :].strip() else " "
    return f"{header}{separator}{text}{ending}"


def with_mark(text: str, mark: str) -> str:
    """The transaction with this mark after its date: `!`, `*`, or none if it's empty."""
    found = _MARK_RE.match(text)
    if not found:
        return text
    date, space, old, after = found.groups(default="")
    if old:
        start = f"{date}{space}{mark}{after}" if mark else f"{date}{space}"
    else:
        start = f"{date} {mark}{space}" if mark else f"{date}{space}"
    return start + text[found.end() :]


def posted_accounts(text: str) -> list[str]:
    """The account of each posting, as it's written there, without the brackets of a virtual one."""
    found = map(_POSTED_RE.match, text.split("\n")[1:])
    return [_in_brackets(match[2])[1] for match in found if match]


def posting_lines(text: str) -> list[int]:
    """The line of each posting, from 1."""
    lines = enumerate(text.split("\n"), 1)
    return [number for number, line in lines if line[:1].isspace() and _POSTED_RE.match(line)]


@dataclass(frozen=True)
class PostingParts:
    """`account` includes a mark or brackets, and `amount` all that's said about it."""

    account: str
    amount: str
    comments: tuple[str, ...]


@dataclass(frozen=True)
class Parts:
    """What a transaction's text consists of besides its mark and its description."""

    date: str
    code: str
    comments: tuple[str, ...]  # without the app's id
    postings: tuple[PostingParts, ...]


def parts_of(text: str) -> Parts:
    header, *lines = _without_id(text).replace("\r\n", "\n").split("\n")
    start = comment_start(header)
    before = _BEFORE_COMMENT_RE.match(header)
    first = before[0] if before else ""
    comments: list[list[str]] = [[header[start + 1 :]] if start >= 0 else []]
    postings: list[tuple[str, str]] = []
    for line in lines:
        said, has_comment, comment = line.partition(";")
        if said.strip():
            account = _ACCOUNT_LINE_RE.match(line)
            assert account is not None  # it has something in it
            said, has_comment, comment = line[account.end() :].partition(";")
            postings.append((account[1], said.strip()))
            comments.append([])
        if has_comment:
            comments[-1].append(comment)
    said_of = [tuple(filter(None, map(str.strip, some))) for some in comments]
    return Parts(
        date=first.split(" ")[0].split("\t")[0],
        code=first.partition("(")[2].removesuffix(")").strip(),
        comments=said_of[0],
        postings=tuple(
            PostingParts(account, amount, below)
            for (account, amount), below in zip(postings, said_of[1:], strict=True)
        ),
    )


def with_comments(text: str, comments: Sequence[Sequence[str]]) -> str:
    """The transaction with comments below each of its lines."""
    return "\n".join(
        "\n".join([line, *(f"    ; {comment}" for comment in below)])
        for line, below in zip(text.split("\n"), comments, strict=True)
    )


def without_given_id(text: str) -> str:
    """Undoes `with_id` for a transaction that had no id, apart from spaces at the line's end."""
    header, *rest = text.split("\n")
    return "\n".join([_GIVEN_ID_RE.sub("", header.rstrip()).rstrip(), *rest])


@dataclass(eq=False)
class Block:
    """An entry (a transaction, a directive or a comment), and the blank lines after it.

    Its text never changes: an edited entry is a new block.
    """

    text: str  # empty only for blank lines at the top of a file
    gap: str  # the end of its last line, and the blank lines that follow

    @cached_property
    def is_transaction(self) -> bool:
        return self.text[:1].isascii() and self.text[:1].isdigit()

    @cached_property
    def id(self) -> str | None:
        return transaction_id(self.text) if self.is_transaction else None

    @cached_property
    def date(self) -> str | None:
        """The day of a transaction, such as 2026-01-31. None if its year is left out."""
        found = _FULL_DATE_RE.match(self.text) if self.is_transaction else None
        return f"{found[1]}-{found[2]:0>2}-{found[3]:0>2}" if found else None

    @cached_property
    def id_values(self) -> tuple[str, ...]:
        """Every id in it that an hledger query finds, one on a posting included."""
        if not self.is_transaction:
            return ()
        tags = _tags(self.text, of_postings=True)
        return tuple(tag.value for tag in tags if tag.name.lower() == "id" and tag.value)

    @cached_property
    def key(self) -> tuple[str, ...] | None:
        """What the entry is about. Two versions of the same entry share it. None for the rest."""
        header, *lines = self.text.split("\n")
        if self.is_transaction:
            return ("transaction", self.id) if self.id else None
        if match := _PRICE_RE.match(header):
            return ("price", re.sub("[/.]", "-", match[1]), match[2] or match[3])
        if match := _ACCOUNT_RE.match(header):
            return ("account", match[1])
        if match := _COMMODITY_RE.match(header):
            quoted, plain = match.groups()
            symbol = re.sub(r"[\d\s.,+-]", "", plain) if quoted is None else quoted
            return ("commodity", symbol)
        if header[:1] in ("~", "="):
            postings = (line.strip() for line in lines)
            accounts = [re.split(r"\s{2,}|\t", line)[0] for line in postings if line[:1] != ";"]
            return ("rule", " ".join(header.split(";")[0].split()), *accounts)
        return None

    @property
    def priced_in(self) -> str | None:
        """The asset in which a `P` directive gives a price."""
        match = _PRICE_RE.match(self.text)
        amount = self.text[match.end() :].partition(";")[0] if match else ""
        symbol = _SYMBOL_RE.search(amount)
        return symbol[1] or symbol[2] if symbol else None

    @property
    def has_decimal_comma(self) -> bool:
        """Whether a `commodity` directive's example has one, such as in 1.000,00 EUR."""
        marks = [mark for mark, _ in self._marks]
        # A mark that's there more than once groups the thousands, so the other one is for decimals.
        return bool(marks) and (marks[-1] == ",") == (marks.count(marks[-1]) == 1)

    @property
    def has_example(self) -> bool:
        """Whether a `commodity` directive shows an amount. hledger wants a point or comma in it."""
        return bool(self._marks)

    @property
    def decimals(self) -> int:
        """How many of them a `commodity` directive's example has."""
        marks = [mark for mark, _ in self._marks]
        return len(self._marks[-1][1]) if marks and marks.count(marks[-1]) == 1 else 0

    @property
    def _marks(self) -> list[tuple[str, str]]:
        """The points and commas in a `commodity` directive's example, with the digits after."""
        example = _QUOTED_RE.sub("", re.sub(";.*", "", self.text))
        return re.findall(r"(?<=\d)([.,])(\d*)", example)


def declared(documents: Mapping[str, Document], kind: str) -> dict[str, dict[str, str]]:
    """What the `account` or `commodity` directives in accounts.journal declare, with tags.

    Of two about the same thing, what the later one says counts, and what only the other one says.
    A name can be missing: `commodity ""` lets hledger accept amounts that don't say of what.
    """
    found: dict[str, dict[str, str]] = {}
    for block in documents[ACCOUNTS].blocks if ACCOUNTS in documents else ():
        if block.key and block.key[0] == kind and block.key[1]:
            found[block.key[1]] = found.get(block.key[1], {}) | tags(block.text)
    return found


def shown_decimals(documents: Mapping[str, Document]) -> dict[str, int]:
    """How many decimals the `commodity` directives in accounts.journal show of each asset.

    One without an example, such as `commodity USD`, doesn't say.
    """
    blocks = documents[ACCOUNTS].blocks if ACCOUNTS in documents else ()
    return {
        block.key[1]: block.decimals
        for block in blocks
        if block.key and block.key[0] == "commodity" and block.has_example
    }


def with_renamed_account(block: Block, old: str, new: str, keep: Collection[str]) -> str:
    """The entry with an account and those under it renamed, except the ones to keep.

    Only the name changes: spacing, amounts and comments stay, also a comment that mentions it.
    So does the query of an automated posting rule, because that's a pattern and not a name.
    """

    def is_under(name: str, account: str) -> bool:
        return name == account or name.startswith(f"{account}:")

    def renamed(match: re.Match[str]) -> str:
        opening, name, after = _in_brackets(match[2])
        before = match[1] + opening
        if is_under(name, old) and not any(is_under(name, account) for account in keep):
            name = new + name[len(old) :]
        return before + name + after

    header, *lines = block.text.split("\n")
    if block.key and block.key[0] == "account":
        header = _DECLARED_RE.sub(renamed, header)
    elif block.is_transaction or header[:1] in ("~", "="):
        lines = [_POSTED_RE.sub(renamed, line) for line in lines]
    return "\n".join([header, *lines])


def _in_brackets(name: str) -> tuple[str, str, str]:
    """The name in a virtual posting's `(name)` or `[name]`, with what's around it."""
    if name[0] in "([" and name[-1] in ")]":
        return name[0], name[1:-1], name[-1]
    return "", name, ""


def _split(text: str) -> Iterator[Block]:
    lines = text.split("\n")
    lines = [f"{line}\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
    entry = gap = ""
    in_comment = False
    for line in lines:
        if in_comment:
            entry += gap + line
            gap = ""
            in_comment = line.rstrip() != "end comment"
        elif not line.strip():
            gap += line
            continue
        elif entry and not gap and line[0].isspace():
            entry += line
        else:
            if entry or gap:
                yield _block(entry, gap)
            entry, gap = line, ""
            in_comment = line.rstrip() == "comment"
    if entry or gap:
        yield _block(entry, gap)


def _block(entry: str, gap: str) -> Block:
    text = entry.removesuffix("\n").removesuffix("\r")
    return Block(text, entry[len(text) :] + gap)


class Document:
    """A journal file that can be changed one entry at a time. All else stays byte for byte."""

    def __init__(self, text: str) -> None:
        self.has_mark = text.startswith(_BYTE_ORDER_MARK)
        self.blocks = list(_split(text.removeprefix(_BYTE_ORDER_MARK)))
        only_windows = 0 < text.count("\n") == text.count("\r\n")
        self._newline = "\r\n" if only_windows else "\n"
        # Made when it's needed. A bulk change would be slow if each step made it anew.
        self._by_id: dict[str, Block] | None = None

    def copy(self) -> Document:
        other = Document("")
        other.blocks = [copy.copy(block) for block in self.blocks]
        other._newline = self._newline
        other.has_mark = self.has_mark
        return other

    def text(self) -> str:
        """All of it, apart from a byte order mark."""
        return "".join(block.text + block.gap for block in self.blocks)

    def content(self) -> bytes:
        return self._with_mark(self.text())

    def saved(self) -> bytes:
        """The content as it should be written, now that it has changed."""
        text = self.text()
        if text and not text.endswith("\n"):
            # hledger refuses a file that ends right after `end comment`.
            text += self._newline
        # An entry added after an unfinished `comment` block, for one, would vanish into it.
        if [b.text for b in _split(text) if b.text] != [b.text for b in self.blocks if b.text]:
            raise DomainValidationError("The entry would run into the text around it.")
        return self._with_mark(text)

    def _with_mark(self, text: str) -> bytes:
        return encode(_BYTE_ORDER_MARK + text if self.has_mark else text)

    def lines(self) -> Iterator[tuple[int, Block]]:
        """Each entry with the number of its first line."""
        line = 1
        for block in self.blocks:
            yield line, block
            line += block.text.count("\n") + block.gap.count("\n")

    def find(self, entry_id: str) -> int | None:
        if self._by_id is None:
            self._by_id = {block.id: block for block in reversed(self.blocks) if block.id}
        block = self._by_id.get(entry_id)
        return self.blocks.index(block) if block else None

    def replace(self, index: int, text: str) -> None:
        old = self.blocks[index]
        new = self.blocks[index] = Block(text, old.gap)
        if self._by_id and new.id and self._by_id.get(new.id) is old:
            self._by_id[new.id] = new
        else:
            self._by_id = None

    def in_own_newlines(self, text: str) -> str:
        return text.replace("\r\n", "\n").replace("\n", self._newline)

    def append(self, text: str, *, blank_line: bool) -> None:
        """Add an entry at the end."""
        if self.blocks:
            last = self.blocks[-1]
            gap = last.gap if last.gap.endswith("\n") else last.gap + self._newline
            if blank_line and last.text and gap.count("\n") < 2:
                gap += self._newline
            last.gap = gap
        block = Block(text, self._newline)
        self.blocks.append(block)
        if self._by_id is not None and block.id:
            self._by_id.setdefault(block.id, block)

    def remove(self, index: int) -> None:
        removed = self.blocks.pop(index)
        self._by_id = None
        if index and index == len(self.blocks):
            # What ended the file still does, instead of the space between the two.
            self.blocks[-1].gap = removed.gap

    def insert_after(self, index: int, block: Block, *, between: str | None = None) -> None:
        """Put an entry back after another one.

        With the space that was in between, if what follows isn't what used to. Then the space
        that is there now stays in front of what follows.
        """
        if between is not None:
            previous = self.blocks[index]
            block.gap, previous.gap = previous.gap, self._line_end(between)
        self.blocks.insert(index + 1, block)
        self._by_id = None

    def insert_apart(self, index: int, text: str) -> None:
        """Put a new entry after another one, with a blank line between the two.

        With -1, it's the first one.
        """
        if index < 0:
            self.insert_before(0, Block(text, self._newline * 2))
            return
        previous = self.blocks[index]
        block = Block(text, self._line_end(previous.gap))
        previous.gap = self._newline * 2 if previous.gap.count("\n") < 2 else previous.gap
        self.blocks.insert(index + 1, block)
        self._by_id = None

    def insert_before(self, index: int, block: Block) -> None:
        block.gap = self._line_end(block.gap)
        self.blocks.insert(index, block)
        self._by_id = None

    def _line_end(self, gap: str) -> str:
        return gap if "\n" in gap else self._newline


def single_transaction(text: str) -> tuple[str, str]:
    """The one transaction in the text, cleaned of blank lines around it, and its year."""
    lines = writable(text).replace("\r\n", "\n").rstrip().split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    text = "\n".join(lines)
    date = _FULL_DATE_RE.match(text)
    if len(Document(text).blocks) != 1 or not date:
        raise DomainValidationError(only_one(lines, has_date=bool(date)))
    return text, date[1]
