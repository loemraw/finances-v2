"""The plain values the engine's modules pass around."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

# Every journal file of the books: its path relative to the folder, and its exact bytes.
Snapshot = dict[str, bytes]


@dataclass(frozen=True)
class Entry:
    """A transaction as it stands in its file."""

    id: str
    text: str  # exactly as in the file, without a trailing newline
    file: str  # relative to the folder
    line: int  # 1-based


@dataclass(frozen=True)
class Change:
    """One entry of the history."""

    id: str
    at: datetime  # with a time zone
    message: str
    diff: str  # unified diff
    # Whether it was taken back. That happens to it later, so it's still the same change.
    undone: bool = field(default=False, compare=False)
