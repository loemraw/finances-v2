"""Every change to the books, and taking one back."""

from __future__ import annotations

from ..books import Books, Change
from ..schemas import ChangeOut, HistoryOut


def read_history(books: Books, *, before: str | None, limit: int) -> HistoryOut:
    changes = books.history(limit=limit + 1, before=before)
    shown, has_more = changes[:limit], len(changes) > limit
    return HistoryOut(
        # Only the very first change, which began the books, has none before it.
        changes=[_out(c, can_undo=has_more or c is not shown[-1]) for c in shown],
        next=shown[-1].id if has_more else None,
    )


def undo_change(books: Books, change_id: str) -> ChangeOut:
    return _out(books.undo(change_id), can_undo=True)


def _out(change: Change, *, can_undo: bool) -> ChangeOut:
    return ChangeOut(
        id=change.id, at=change.at, message=change.message, diff=change.diff, can_undo=can_undo
    )
