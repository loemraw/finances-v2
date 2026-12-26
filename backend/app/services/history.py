"""Every change to the books, and taking one back."""

from __future__ import annotations

from ..books import Books
from ..schemas import ChangeOut, HistoryOut
from .bank_journal import refuse_twice
from .budget import refuse_added_up_targets


def read_history(books: Books, *, before: str | None, limit: int) -> HistoryOut:
    changes = books.history(limit=limit + 1, before=before)
    shown, has_more = changes[:limit], len(changes) > limit
    return HistoryOut(
        changes=[
            ChangeOut(
                id=change.id,
                at=change.at,
                message=change.message,
                diff=change.diff,
                undone=change.undone,
                # Only the very first change, which began the books, has none before it.
                can_undo=not change.undone and (has_more or change is not shown[-1]),
            )
            for change in shown
        ],
        next=shown[-1].id if has_more else None,
    )


def undo_change(books: Books, change_id: str) -> None:
    books.undo(change_id, judge=refuse_added_up_targets, check_bank=refuse_twice)
