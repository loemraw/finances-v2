"""Domain services for category groups, categories, and tags."""

from __future__ import annotations

from typing import Any, cast

from sqlalchemy import Select, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from ..ledger import ledger_commit
from ..models import Category, CategoryGroup, Tag
from ..schemas import (
    CategoryCreateIn,
    CategoryGroupCreateIn,
    CategoryGroupOut,
    CategoryGroupUpdateIn,
    CategoryOut,
    CategoryUpdateIn,
    EntityStatus,
    TagCreateIn,
    TagOut,
    TagUpdateIn,
)
from ..validation import in_int64_range, utc_now_iso
from .budget_targets import stop_targets
from .errors import ConflictError, NotFoundError


def _is_unique_violation(exc: IntegrityError) -> bool:
    return "UNIQUE constraint failed" in str(exc.orig)


def to_category_out(category: Category) -> CategoryOut:
    return CategoryOut(
        id=category.id,
        group_id=category.group_id,
        group_name=category.group.name,
        name=category.name,
        sort_order=category.sort_order,
        status=cast(EntityStatus, category.status),
        archived_at=category.archived_at,
        created_at=category.created_at,
        updated_at=category.updated_at,
    )


def to_category_group_out(
    group: CategoryGroup, *, include_archived_categories: bool = True
) -> CategoryGroupOut:
    cats = (
        group.categories
        if include_archived_categories
        else [c for c in group.categories if c.status == "active"]
    )
    ordered_cats = sorted(cats, key=lambda c: (c.sort_order, c.name.lower(), c.id))
    return CategoryGroupOut(
        id=group.id,
        name=group.name,
        sort_order=group.sort_order,
        status=cast(EntityStatus, group.status),
        archived_at=group.archived_at,
        created_at=group.created_at,
        updated_at=group.updated_at,
        categories=[to_category_out(c) for c in ordered_cats],
    )


def to_tag_out(tag: Tag) -> TagOut:
    return TagOut(
        id=tag.id,
        name=tag.name,
        status=cast(EntityStatus, tag.status),
        archived_at=tag.archived_at,
        created_at=tag.created_at,
        updated_at=tag.updated_at,
    )


def _load_category_group(session: Session, group_id: int) -> CategoryGroup:
    if not in_int64_range(group_id):
        raise NotFoundError(f"Category group {group_id} not found")
    stmt = (
        select(CategoryGroup)
        .where(CategoryGroup.id == group_id)
        .options(selectinload(CategoryGroup.categories))
        .execution_options(populate_existing=True)
    )
    group = session.scalars(stmt).unique().one_or_none()
    if group is None:
        raise NotFoundError(f"Category group {group_id} not found")
    return group


def load_category(session: Session, category_id: int) -> Category:
    return load_categories(session, {category_id})[category_id]


def load_categories(session: Session, category_ids: set[int]) -> dict[int, Category]:
    if not category_ids:
        return {}
    for cid in category_ids:
        if not in_int64_range(cid):
            raise NotFoundError(f"Category {cid} not found")
    rows = (
        session.scalars(
            select(Category)
            .where(Category.id.in_(category_ids))
            .options(joinedload(Category.group))
            .execution_options(populate_existing=True)
        )
        .unique()
        .all()
    )
    found = {cat.id: cat for cat in rows}
    for cid in sorted(category_ids):
        if cid not in found:
            raise NotFoundError(f"Category {cid} not found")
    return found


def require_active_category(category: Category) -> None:
    if category.status != "active":
        raise ConflictError(f"Category {category.id} is archived")
    if category.group.status != "active":
        raise ConflictError(f"Category group {category.group_id} is archived")


def list_category_groups(
    session: Session, *, include_archived: bool = False
) -> list[CategoryGroupOut]:
    stmt = (
        select(CategoryGroup)
        .options(selectinload(CategoryGroup.categories))
        .order_by(
            CategoryGroup.sort_order.asc(),
            func.lower(CategoryGroup.name).asc(),
            CategoryGroup.id.asc(),
        )
    )
    if not include_archived:
        stmt = stmt.where(CategoryGroup.status == "active")
    groups = session.scalars(stmt).unique().all()
    return [
        to_category_group_out(group, include_archived_categories=include_archived)
        for group in groups
    ]


def create_category_group(
    session: Session, payload: CategoryGroupCreateIn, *, actor: str = "user"
) -> CategoryGroupOut:
    dup = session.scalar(
        select(CategoryGroup.id)
        .where(func.lower(CategoryGroup.name) == func.lower(payload.name))
        .limit(1)
    )
    if dup is not None:
        raise ConflictError(f"Category group {payload.name!r} already exists")

    now = utc_now_iso()
    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "category_group"},
        ):
            group = CategoryGroup(
                name=payload.name,
                sort_order=payload.sort_order,
                status="active",
                archived_at=None,
                created_at=now,
                updated_at=now,
            )
            session.add(group)
            session.flush()
    except IntegrityError as exc:
        if _is_unique_violation(exc):
            raise ConflictError(f"Category group {payload.name!r} already exists") from exc
        raise

    return to_category_group_out(
        _load_category_group(session, group.id), include_archived_categories=True
    )


def get_category_group(session: Session, group_id: int) -> CategoryGroupOut:
    return to_category_group_out(
        _load_category_group(session, group_id), include_archived_categories=True
    )


def _apply_changes(node: Category | CategoryGroup, changes: dict[str, Any], *, now: str) -> None:
    for field, value in changes.items():
        setattr(node, field, value)
    if "status" in changes:
        node.archived_at = now if node.status == "archived" else None
    node.updated_at = now


def _category_group_changes(
    session: Session, group_id: int, payload: CategoryGroupUpdateIn
) -> tuple[CategoryGroup, dict[str, Any]]:
    """Validate payload against the stored group; return the group and the fields that differ."""
    group = _load_category_group(session, group_id)
    requested = payload.model_dump(exclude_unset=True, exclude={"reason"})
    changes = {field: v for field, v in requested.items() if v != getattr(group, field)}
    if "name" in changes:
        dup = session.scalar(
            select(CategoryGroup.id)
            .where(
                func.lower(CategoryGroup.name) == func.lower(changes["name"]),
                CategoryGroup.id != group_id,
            )
            .limit(1)
        )
        if dup is not None:
            raise ConflictError(f"Category group {changes['name']!r} already exists")
    if changes.get("status") == "archived" and any(c.status == "active" for c in group.categories):
        raise ConflictError(f"Category group {group_id} has active categories")
    return group, changes


def update_category_group(
    session: Session,
    group_id: int,
    payload: CategoryGroupUpdateIn,
    *,
    actor: str = "user",
) -> CategoryGroupOut:
    _, changes = _category_group_changes(session, group_id, payload)
    if changes:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "category_group", "category_group_id": group_id},
        ):
            # Active categories may have been added, or the name taken, since the check above.
            group, changes = _category_group_changes(session, group_id, payload)
            _apply_changes(group, changes, now=utc_now_iso())

    return to_category_group_out(
        _load_category_group(session, group_id), include_archived_categories=True
    )


def ordered_categories() -> Select[Category]:
    return (
        select(Category)
        .join(CategoryGroup, Category.group_id == CategoryGroup.id)
        .options(joinedload(Category.group))
        .order_by(
            CategoryGroup.sort_order.asc(),
            func.lower(CategoryGroup.name).asc(),
            CategoryGroup.id.asc(),
            Category.sort_order.asc(),
            func.lower(Category.name).asc(),
            Category.id.asc(),
        )
    )


def list_categories(
    session: Session,
    *,
    include_archived: bool = False,
    group_id: int | None = None,
) -> list[CategoryOut]:
    if group_id is not None and not in_int64_range(group_id):
        return []

    stmt = ordered_categories()
    if not include_archived:
        stmt = stmt.where(Category.status == "active", CategoryGroup.status == "active")
    if group_id is not None:
        stmt = stmt.where(Category.group_id == group_id)

    rows = session.scalars(stmt).unique().all()
    return [to_category_out(cat) for cat in rows]


def _require_active_group(session: Session, group_id: int) -> None:
    if not in_int64_range(group_id):
        raise NotFoundError(f"Category group {group_id} not found")
    group = session.get(CategoryGroup, group_id, populate_existing=True)
    if group is None:
        raise NotFoundError(f"Category group {group_id} not found")
    if group.status != "active":
        raise ConflictError(f"Category group {group_id} is archived")


def create_category(
    session: Session, payload: CategoryCreateIn, *, actor: str = "user"
) -> CategoryOut:
    _require_active_group(session, payload.group_id)

    dup = session.scalar(
        select(Category.id)
        .where(
            Category.group_id == payload.group_id,
            func.lower(Category.name) == func.lower(payload.name),
        )
        .limit(1)
    )
    if dup is not None:
        raise ConflictError(f"Category {payload.name!r} already exists in group {payload.group_id}")

    now = utc_now_iso()
    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "category", "group_id": payload.group_id},
        ):
            # The group may have been archived since the check above.
            _require_active_group(session, payload.group_id)
            category = Category(
                group_id=payload.group_id,
                name=payload.name,
                sort_order=payload.sort_order,
                status="active",
                archived_at=None,
                created_at=now,
                updated_at=now,
            )
            session.add(category)
            session.flush()
    except IntegrityError as exc:
        if _is_unique_violation(exc):
            raise ConflictError(
                f"Category {payload.name!r} already exists in group {payload.group_id}"
            ) from exc
        raise

    return to_category_out(load_category(session, category.id))


def get_category(session: Session, category_id: int) -> CategoryOut:
    return to_category_out(load_category(session, category_id))


def _category_changes(
    session: Session, category_id: int, payload: CategoryUpdateIn
) -> tuple[Category, dict[str, Any]]:
    """Validate payload against the stored category; return it and the fields that differ."""
    category = load_category(session, category_id)
    requested = payload.model_dump(exclude_unset=True, exclude={"reason"})
    changes = {field: v for field, v in requested.items() if v != getattr(category, field)}

    group = category.group
    if "group_id" in changes:
        group = _load_category_group(session, changes["group_id"])
        if group.status != "active":
            raise ConflictError(f"Cannot move category into archived group {group.id}")
    if changes.get("status") == "active" and group.status != "active":
        raise ConflictError(f"Cannot activate category while its group {group.id} is archived")

    if "group_id" in changes or "name" in changes:
        next_name = changes.get("name", category.name)
        dup = session.scalar(
            select(Category.id)
            .where(
                Category.group_id == group.id,
                func.lower(Category.name) == func.lower(next_name),
                Category.id != category_id,
            )
            .limit(1)
        )
        if dup is not None:
            raise ConflictError(f"Category {next_name!r} already exists in group {group.id}")
    return category, changes


def update_category(
    session: Session,
    category_id: int,
    payload: CategoryUpdateIn,
    *,
    actor: str = "user",
) -> CategoryOut:
    _, changes = _category_changes(session, category_id, payload)
    if changes:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "category", "category_id": category_id},
        ):
            # The category or its group may have been archived since the check above.
            category, changes = _category_changes(session, category_id, payload)
            now = utc_now_iso()
            _apply_changes(category, changes, now=now)
            if changes.get("status") == "archived":
                stop_targets(session, category_id, now=now)

    return to_category_out(load_category(session, category_id))


def list_tags(session: Session, *, include_archived: bool = False) -> list[TagOut]:
    stmt = select(Tag).order_by(func.lower(Tag.name).asc(), Tag.id.asc())
    if not include_archived:
        stmt = stmt.where(Tag.status == "active")
    rows = session.scalars(stmt).all()
    return [to_tag_out(tag) for tag in rows]


def create_tag(session: Session, payload: TagCreateIn, *, actor: str = "user") -> TagOut:
    dup = session.scalar(
        select(Tag.id).where(func.lower(Tag.name) == func.lower(payload.name)).limit(1)
    )
    if dup is not None:
        raise ConflictError(f"Tag {payload.name!r} already exists")

    now = utc_now_iso()
    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "tag"},
        ):
            tag = Tag(
                name=payload.name,
                status="active",
                archived_at=None,
                created_at=now,
                updated_at=now,
            )
            session.add(tag)
            session.flush()
    except IntegrityError as exc:
        if _is_unique_violation(exc):
            raise ConflictError(f"Tag {payload.name!r} already exists") from exc
        raise

    return to_tag_out(tag)


def get_tag(session: Session, tag_id: int) -> TagOut:
    if not in_int64_range(tag_id):
        raise NotFoundError(f"Tag {tag_id} not found")
    tag = session.get(Tag, tag_id)
    if tag is None:
        raise NotFoundError(f"Tag {tag_id} not found")
    return to_tag_out(tag)


def update_tag(
    session: Session, tag_id: int, payload: TagUpdateIn, *, actor: str = "user"
) -> TagOut:
    if not in_int64_range(tag_id):
        raise NotFoundError(f"Tag {tag_id} not found")
    tag = session.get(Tag, tag_id)
    if tag is None:
        raise NotFoundError(f"Tag {tag_id} not found")

    next_name = (
        payload.name
        if "name" in payload.model_fields_set and payload.name is not None
        else tag.name
    )
    next_status = (
        payload.status
        if "status" in payload.model_fields_set and payload.status is not None
        else tag.status
    )

    if next_name != tag.name:
        dup = session.scalar(
            select(Tag.id)
            .where(func.lower(Tag.name) == func.lower(next_name), Tag.id != tag_id)
            .limit(1)
        )
        if dup is not None:
            raise ConflictError(f"Tag {next_name!r} already exists")

    if next_name == tag.name and next_status == tag.status:
        return to_tag_out(tag)

    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "tag", "tag_id": tag_id},
        ):
            now = utc_now_iso()
            tag.name = next_name
            if next_status != tag.status:
                tag.status = next_status
                tag.archived_at = now if next_status == "archived" else None
            tag.updated_at = now
    except IntegrityError as exc:
        if _is_unique_violation(exc):
            raise ConflictError(f"Tag {next_name!r} already exists") from exc
        raise

    return to_tag_out(tag)
