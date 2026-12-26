"""What the files of the books say by themselves, without asking hledger."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import cached_property

from .journal import Document, declared
from .rules import Rule, read_rules


class State:
    """The books at one moment. The files are only read once something is asked."""

    def __init__(self, read: Callable[[], Mapping[str, Document]]) -> None:
        self._read = read

    @cached_property
    def _documents(self) -> Mapping[str, Document]:
        return self._read()

    @cached_property
    def names(self) -> list[str]:
        """The declared accounts, which are all there are in books that hledger accepts."""
        return [
            block.key[1]
            for document in self._documents.values()
            for block in document.blocks
            if block.text.startswith("account") and block.key and block.key[0] == "account"
        ]

    @cached_property
    def accounts(self) -> dict[str, dict[str, str]]:
        """Like `Books.accounts`."""
        return declared(self._documents, "account")

    @cached_property
    def rules(self) -> list[Rule]:
        """Like `Books.rules`."""
        return read_rules(self._documents)
