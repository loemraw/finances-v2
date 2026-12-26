"""Taking one change back while later changes to other entries stay.

`git revert` works on lines, and gives up as soon as a later change is right next to the one to
undo. This works on entries. Each has a key that says what it is about (see `Block.key`), and an
entry may be put back if it's still exactly how the change left it.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Set
from contextlib import suppress
from dataclasses import dataclass
from difflib import SequenceMatcher

from ..services.errors import ConflictError, DomainValidationError
from .journal import Block, Document, decode, with_id, without_given_id
from .records import Snapshot

_CHANGED_SINCE = (
    "Something in this change was changed again later, so it can't be undone by itself. "
    "Undo the later change first."
)

_Key = tuple[str, ...]  # see `Block.key`
# What makes two blocks the same version of the same entry.
_Token = tuple[_Key | None, str]


@dataclass(frozen=True)
class Standing:
    """Where a change stands among those that took it back and brought it back again."""

    original: str  # the change that all of them are about, which may be this one
    takes_back: bool  # as opposed to making or redoing it
    undone: bool


def standings(history: Mapping[str, str | None]) -> dict[str, Standing]:
    """For each change, given newest first with the one it undid."""
    found: dict[str, tuple[str, bool]] = {}
    is_back: dict[str, bool] = {}  # whether the last one about it took it back
    for change, undid in reversed(list(history.items())):
        original, took_back = found.get(undid, (change, True)) if undid else (change, True)
        found[change] = original, not took_back
        is_back[original] = not took_back
    return {
        change: Standing(original, takes_back, undone=takes_back != is_back[original])
        for change, (original, takes_back) in found.items()
    }


def added_declarations(before: Snapshot, after: Snapshot) -> set[_Key]:
    """The accounts and assets that are declared in `after` and not yet in `before`."""

    def declared(files: Snapshot, others: Snapshot) -> set[_Key]:
        changed = (text for name, text in files.items() if others.get(name) != text)
        keys = {block.key for text in changed for block in Document(decode(text)).blocks}
        return {key for key in keys if key and key[0] in ("account", "commodity")}

    return declared(after, before) - declared(before, after)


def has_newer_account_under(names: Set[str], after: Snapshot, now: Snapshot) -> bool:
    """Whether there's an account below one of these now that wasn't there in `after`.

    The books are only accepted with every account declared, so the files say which there are.
    """

    def accounts(files: Snapshot) -> set[str]:
        documents = (Document(decode(text)) for text in files.values() if b"account" in text)
        keys = (block.key for document in documents for block in document.blocks)
        return {key[1] for key in keys if key and key[0] == "account"}

    newer = accounts(now) - accounts(after)
    return any(account.startswith(f"{name}:") for account in newer for name in names)


def undo(
    before: Snapshot,
    after: Snapshot,
    now: Snapshot,
    documents: Mapping[str, Document],
    keep: Set[_Key] = frozenset(),
) -> Snapshot:
    """The files of `now` without the step from `before` to `after`.

    `documents` are those of the files that hledger reads now, as opposed to a spare copy. Entries
    about something in `keep` stay, even if this step added them.
    """
    result = dict(now)
    touched = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    put_back: set[str] = set()
    for name in touched:
        old, new, current = (
            Document(decode(files.get(name, b""))) for files in (before, after, now)
        )
        had_ids = all(block.id for block in _transactions(old))
        _recognize(old, current)
        _recognize(new, current)
        put_back.update(block.id for block in old.blocks if block.id)
        if now.get(name) == after.get(name) and had_ids and not keep & _keys(new):
            restored = before.get(name)
        else:
            _undo_in_file(old, new, current, keep)
            content = current.content()
            restored = content if content == now.get(name) else current.saved()
            if not current.text() and name not in before:
                restored = None
        if restored is None:
            result.pop(name, None)
        else:
            result[name] = restored
    years = [name for name in now if name.startswith("transactions/")]
    if years and not any(name.startswith("transactions/") for name in result):
        # hledger refuses an include that finds no file.
        result[min(years)] = b""
    if result == now:
        if keep:
            raise ConflictError("Later changes use what this change declared, so it has to stay.")
        raise ConflictError("There's nothing left of this change to undo.")
    ids = Counter(
        block.id
        for name in touched & result.keys()
        for block in _transactions(Document(decode(result[name])))
    )
    elsewhere = [document for name, document in documents.items() if name not in touched]
    if any(
        ids[entry_id] + sum(document.find(entry_id) is not None for document in elsewhere) > 1
        for entry_id in put_back
    ):
        raise ConflictError(_CHANGED_SINCE)
    return result


def merge(current: bytes, before: bytes, after: bytes) -> bytes | None:
    """`current` with the step from `before` to `after` made in it as well.

    None if it's in there already, or if it clashes with what else is.
    """
    old, new, now = (Document(decode(content)) for content in (before, after, current))
    # A comment that the step removes and that's still there tells that it isn't in it.
    was, becomes, others = (_unkeyed(document) for document in (old, new, now))
    if not any(was[text] == 1 and not becomes[text] and others[text] for text in was):
        with suppress(ConflictError, DomainValidationError):
            _undo_in_file(old, new, Document(decode(current)))
            return None
    try:
        _undo_in_file(new, old, now)
        return now.saved()
    except (ConflictError, DomainValidationError):
        return None


def _keys(document: Document) -> set[_Key]:
    return {block.key for block in document.blocks if block.key}


def _transactions(document: Document) -> list[Block]:
    return [block for block in document.blocks if block.is_transaction]


def _recognize(document: Document, current: Document) -> None:
    """Give transactions from before they had an id the one they got soon after.

    Someone who commits by hand leaves such versions in the history.
    """
    if all(block.id for block in _transactions(document)):
        return
    given = {without_given_id(block.text): block.id for block in _transactions(current) if block.id}
    for index, block in enumerate(document.blocks):
        if block.is_transaction and not block.id:
            entry_id = given.pop(without_given_id(block.text), None)
            if entry_id:
                document.replace(index, with_id(block.text, entry_id))


def _undo_in_file(
    before: Document, after: Document, now: Document, keep: Set[_Key] = frozenset()
) -> None:
    _refuse_if_changed_since(before, after, now)
    steps = _difference(before, after)
    added = [i for _, indexes in steps for i in indexes if after.blocks[i].key not in keep]
    blocks = _locate(after, added, now)

    def put_in_place_of(index: int, old: Block) -> None:
        now.replace(now.blocks.index(blocks.pop(index)), old.text)

    # An entry that the change edited gets its old text back in place.
    edited: defaultdict[_Key, list[int]] = defaultdict(list)
    for index in added:
        if key := after.blocks[index].key:
            edited[key].append(index)
    gone = set()
    for removed, _ in steps:
        for index in removed:
            old = before.blocks[index]
            if old.key and edited[old.key]:
                put_in_place_of(edited[old.key].pop(0), old)
            else:
                gone.add(index)
    # So does what made way for another of its kind, such as an edited comment.
    for removed, indexes in steps:
        for index in (i for i in removed if i in gone):
            old = before.blocks[index]
            alike = (i for i in indexes if i in blocks and _kind(after.blocks[i]) == _kind(old))
            if (instead := next(alike, None)) is not None:
                put_in_place_of(instead, old)
                gone.remove(index)
    for block in blocks.values():
        now.remove(now.blocks.index(block))
    _put_back(before, sorted(gone), now)


def _kind(block: Block) -> str:
    if block.is_transaction:
        return "transaction"
    return block.key[0] if block.key else ""


def _refuse_if_changed_since(before: Document, after: Document, now: Document) -> None:
    old, new, current = (_versions(document) for document in (before, after, now))
    for key in old.keys() | new.keys():
        # Later prices or rules for the same thing count as a change to it, so all must match.
        if old[key] != new[key] and current[key] != new[key]:
            raise ConflictError(_CHANGED_SINCE)
    old_others, new_others, others = (_unkeyed(document) for document in (before, after, now))
    for text, count in new_others.items():
        if count > old_others[text] and others[text] < count:
            raise ConflictError(_CHANGED_SINCE)


def _versions(document: Document) -> defaultdict[tuple[str, ...], Counter[str]]:
    versions: defaultdict[tuple[str, ...], Counter[str]] = defaultdict(Counter)
    for block in document.blocks:
        if block.key:
            versions[block.key][block.text] += 1
    return versions


def _unkeyed(document: Document) -> Counter[str]:
    return Counter(block.text for block in document.blocks if block.text and not block.key)


def _token(block: Block) -> _Token:
    return block.key, block.text


def _difference(before: Document, after: Document) -> list[tuple[list[int], list[int]]]:
    """Which blocks are only in `before`, and which only in `after`. Moved ones are in neither.

    For each place with a difference, from top to bottom.
    """
    old, new = ([_token(block) for block in document.blocks] for document in (before, after))
    matcher = SequenceMatcher(None, old, new, autojunk=False)
    steps = [step for step in matcher.get_opcodes() if step[0] != "equal"]
    removed = [i for _, start, end, _, _ in steps for i in range(start, end) if old[i][1]]
    added = [i for _, _, _, start, end in steps for i in range(start, end) if new[i][1]]
    moved = Counter(old[i] for i in removed) & Counter(new[i] for i in added)
    only_old, only_new = set(_without(removed, old, moved)), set(_without(added, new, moved))
    return [
        (
            [i for i in range(start, end) if i in only_old],
            [i for i in range(new_start, new_end) if i in only_new],
        )
        for _, start, end, new_start, new_end in steps
    ]


def _without(indexes: list[int], tokens: list[_Token], moved: Counter[_Token]) -> list[int]:
    left = Counter(moved)
    kept = []
    for index in indexes:
        if left[tokens[index]]:
            left[tokens[index]] -= 1
        else:
            kept.append(index)
    return kept


def _locate(after: Document, indexes: list[int], now: Document) -> dict[int, Block]:
    """Which block of `now` each of these blocks of `after` is.

    Of several that are alike, it's the one with the same neighbors.
    """
    alike: defaultdict[_Token, list[int]] = defaultdict(list)
    for i, block in enumerate(now.blocks):
        alike[_token(block)].append(i)

    found: dict[int, Block] = {}
    for index in indexes:
        candidates = alike[_token(after.blocks[index])]
        wanted = _neighbors(after, index)
        scores = [
            sum(a == b for a, b in zip(wanted, _neighbors(now, i), strict=True)) for i in candidates
        ]
        best = candidates.pop(scores.index(max(scores)))
        found[index] = now.blocks[best]
    return found


def _neighbors(document: Document, index: int) -> tuple[str | None, str | None]:
    blocks = document.blocks
    return (
        blocks[index - 1].text if index else None,
        blocks[index + 1].text if index + 1 < len(blocks) else None,
    )


def _put_back(before: Document, indexes: list[int], now: Document) -> None:
    """Insert removed entries next to the closest entry that was near them and is still there."""
    there = _by_subject(now)
    was_there = _by_subject(before)

    def place(index: int) -> int | None:
        """Where a block of `before` is now."""
        block = before.blocks[index]
        found = there[_subject(block)]
        # Comments that are alike can't be told apart, so they say nothing about the place.
        if not found or not (block.key or len(found) == len(was_there[_subject(block)]) == 1):
            return None
        return now.blocks.index(found[-1])

    last = len(before.blocks) - 1
    for index in indexes:
        old = before.blocks[index]
        block = Block(old.text, old.gap)
        following = {_subject(old) for old in before.blocks[index + 1 : index + 2]}
        earlier = next((i for i in range(index - 1, -1, -1) if place(i) is not None), None)
        later = next((i for i in range(index + 1, last + 1) if place(i) is not None), None)
        if earlier is not None and (position := place(earlier)) is not None:
            if later is not None:
                following.add(_subject(before.blocks[later]))
            follower = now.blocks[position + 1] if position + 1 < len(now.blocks) else None
            undisturbed = follower is not None and _subject(follower) in following
            between = None if undisturbed else before.blocks[index - 1].gap
            now.insert_after(position, block, between=between)
        elif later is not None and (position := place(later)) is not None:
            now.insert_before(position, block)
        else:
            now.append(block.text, blank_line=old.is_transaction)
            block = now.blocks[-1]
        there[_subject(block)].append(block)


def _subject(block: Block) -> tuple[str, ...]:
    return block.key or ("text", block.text)


def _by_subject(document: Document) -> defaultdict[tuple[str, ...], list[Block]]:
    blocks: defaultdict[tuple[str, ...], list[Block]] = defaultdict(list)
    for block in document.blocks:
        if block.text:
            blocks[_subject(block)].append(block)
    return blocks
