"""The books as they were at some point in their history."""

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property
from pathlib import Path

from .draft import texts_of
from .hledger import Hledger, Names
from .journal import Document, declared


class PastBooks:
    """Answers like `Books`, from a copy of its files in a folder of its own."""

    def __init__(self, folder: Path, hledger: Hledger, documents: dict[str, Document]) -> None:
        """Use `Books.before` instead."""
        self._folder = folder
        self._hledger = hledger
        self._documents = documents

    def outputs(self, *commands: Sequence[str], also: str = "") -> list[str]:
        return self._hledger.outputs_at_once(self._folder, commands, also)

    def names(self) -> Names:
        return self._names

    @cached_property
    def _names(self) -> Names:
        return self._hledger.names(self._folder)

    def texts(self) -> dict[str, str]:
        return texts_of(self._documents)

    def has_ids(self) -> bool:
        """Whether every transaction has one. The app adds those that are missing."""
        blocks = (block for document in self._documents.values() for block in document.blocks)
        return all(block.id for block in blocks if block.is_transaction)

    def accounts(self) -> dict[str, dict[str, str]]:
        return declared(self._documents, "account")
