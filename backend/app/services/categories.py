"""Domain services for category groups, categories, and tags."""

from __future__ import annotations

from typing import cast

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from ..ledger import ledger_commit
from ..models import Category, CategoryGroup, Tag
from ..schemas import (
    CategoryCreateIn,
    CategoryGroupCreateIn,
    CategoryGroupKind,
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
from .errors import ConflictError, NotFoundError


def _is_unique_violation(exc: IntegrityError) -> bool:
    return "UNIQUE constraint failed" in str(exc.orig)


def to_category_out(category: Category) -> CategoryOut:
    return CategoryOut(
        id=category.id,
        group_id=category.group_id,
        group_name=category.group.name,
        group_kind=cast(CategoryGroupKind, category.group.kind),
        name=category.name,
        exclude_from_totals=category.exclude_from_totals,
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
        kind=cast(CategoryGroupKind, group.kind),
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


def _load_category(session: Session, category_id: int) -> Category:
    if not in_int64_range(category_id):
        raise NotFoundError(f"Category {category_id} not found")
    stmt = (
        select(Category)
        .where(Category.id == category_id)
        .options(joinedload(Category.group))
        .execution_options(populate_existing=True)
    )
    category = session.scalars(stmt).unique().one_or_none()
    if category is None:
        raise NotFoundError(f"Category {category_id} not found")
    return category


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
        .where(func.lower(CategoryGroup.name) == payload.name.lower())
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
                kind=payload.kind,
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


def update_category_group(
    session: Session,
    group_id: int,
    payload: CategoryGroupUpdateIn,
    *,
    actor: str = "user",
) -> CategoryGroupOut:
    group = _load_category_group(session, group_id)

    next_name = (
        payload.name
        if "name" in payload.model_fields_set and payload.name is not None
        else group.name
    )
    next_kind = (
        payload.kind
        if "kind" in payload.model_fields_set and payload.kind is not None
        else group.kind
    )
    next_sort_order = (
        payload.sort_order
        if "sort_order" in payload.model_fields_set and payload.sort_order is not None
        else group.sort_order
    )
    next_status = (
        payload.status
        if "status" in payload.model_fields_set and payload.status is not None
        else group.status
    )

    if next_name.lower() != group.name.lower():
        dup = session.scalar(
            select(CategoryGroup.id)
            .where(
                func.lower(CategoryGroup.name) == next_name.lower(),
                CategoryGroup.id != group_id,
            )
            .limit(1)
        )
        if dup is not None:
            raise ConflictError(f"Category group {next_name!r} already exists")

    changed = (
        next_name != group.name
        or next_kind != group.kind
        or next_sort_order != group.sort_order
        or next_status != group.status
    )
    if not changed:
        return to_category_group_out(group, include_archived_categories=True)

    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "category_group", "category_group_id": group_id},
        ):
            now = utc_now_iso()
            group.name = next_name
            group.kind = next_kind
            group.sort_order = next_sort_order
            if next_status != group.status:
                group.status = next_status
                group.archived_at = now if next_status == "archived" else None
            group.updated_at = now
    except IntegrityError as exc:
        if _is_unique_violation(exc):
            raise ConflictError(f"Category group {next_name!r} already exists") from exc
        raise

    return to_category_group_out(
        _load_category_group(session, group_id), include_archived_categories=True
    )


def list_categories(
    session: Session,
    *,
    include_archived: bool = False,
    group_id: int | None = None,
) -> list[CategoryOut]:
    if group_id is not None and not in_int64_range(group_id):
        return []

    stmt = (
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
    if not include_archived:
        stmt = stmt.where(Category.status == "active", CategoryGroup.status == "active")
    if group_id is not None:
        stmt = stmt.where(Category.group_id == group_id)

    rows = session.scalars(stmt).unique().all()
    return [to_category_out(cat) for cat in rows]


def create_category(
    session: Session, payload: CategoryCreateIn, *, actor: str = "user"
) -> CategoryOut:
    if not in_int64_range(payload.group_id):
        raise NotFoundError(f"Category group {payload.group_id} not found")
    group = session.get(CategoryGroup, payload.group_id)
    if group is None:
        raise NotFoundError(f"Category group {payload.group_id} not found")
    if group.status != "active":
        raise ConflictError(f"Category group {group.id} is archived")

    dup = session.scalar(
        select(Category.id)
        .where(
            Category.group_id == payload.group_id,
            func.lower(Category.name) == payload.name.lower(),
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
            category = Category(
                group_id=payload.group_id,
                name=payload.name,
                exclude_from_totals=payload.exclude_from_totals,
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

    return to_category_out(_load_category(session, category.id))


def get_category(session: Session, category_id: int) -> CategoryOut:
    return to_category_out(_load_category(session, category_id))


def update_category(
    session: Session,
    category_id: int,
    payload: CategoryUpdateIn,
    *,
    actor: str = "user",
) -> CategoryOut:
    category = _load_category(session, category_id)

    next_group_id = (
        payload.group_id
        if "group_id" in payload.model_fields_set and payload.group_id is not None
        else category.group_id
    )
    next_name = (
        payload.name
        if "name" in payload.model_fields_set and payload.name is not None
        else category.name
    )
    next_exclude = (
        payload.exclude_from_totals
        if (
            "exclude_from_totals" in payload.model_fields_set
            and payload.exclude_from_totals is not None
        )
        else category.exclude_from_totals
    )
    next_sort_order = (
        payload.sort_order
        if "sort_order" in payload.model_fields_set and payload.sort_order is not None
        else category.sort_order
    )
    next_status = (
        payload.status
        if "status" in payload.model_fields_set and payload.status is not None
        else category.status
    )

    if next_group_id != category.group_id:
        if not in_int64_range(next_group_id):
            raise NotFoundError(f"Category group {next_group_id} not found")
        target_group = session.get(CategoryGroup, next_group_id)
        if target_group is None:
            raise NotFoundError(f"Category group {next_group_id} not found")
        if target_group.status != "active":
            raise ConflictError(f"Cannot move category into archived group {next_group_id}")
    else:
        target_group = category.group

    if next_status == "active" and category.status != "active" and target_group.status != "active":
        raise ConflictError(
            f"Cannot activate category while its group {target_group.id} is archived"
        )

    if next_group_id != category.group_id or next_name.lower() != category.name.lower():
        dup = session.scalar(
            select(Category.id)
            .where(
                Category.group_id == next_group_id,
                func.lower(Category.name) == next_name.lower(),
                Category.id != category_id,
            )
            .limit(1)
        )
        if dup is not None:
            raise ConflictError(f"Category {next_name!r} already exists in group {next_group_id}")

    changed = (
        next_group_id != category.group_id
        or next_name != category.name
        or next_exclude != category.exclude_from_totals
        or next_sort_order != category.sort_order
        or next_status != category.status
    )
    if not changed:
        return to_category_out(category)

    try:
        with ledger_commit(
            session,
            actor=actor,
            reason=payload.reason,
            metadata={"entity": "category", "category_id": category_id},
        ):
            now = utc_now_iso()
            category.group_id = next_group_id
            category.name = next_name
            category.exclude_from_totals = next_exclude
            category.sort_order = next_sort_order
            if next_status != category.status:
                category.status = next_status
                category.archived_at = now if next_status == "archived" else None
            category.updated_at = now
    except IntegrityError as exc:
        if _is_unique_violation(exc):
            raise ConflictError(
                f"Category {next_name!r} already exists in group {next_group_id}"
            ) from exc
        raise

    return to_category_out(_load_category(session, category_id))


def list_tags(session: Session, *, include_archived: bool = False) -> list[TagOut]:
    stmt = select(Tag).order_by(func.lower(Tag.name).asc(), Tag.id.asc())
    if not include_archived:
        stmt = stmt.where(Tag.status == "active")
    rows = session.scalars(stmt).all()
    return [to_tag_out(tag) for tag in rows]


def create_tag(session: Session, payload: TagCreateIn, *, actor: str = "user") -> TagOut:
    dup = session.scalar(
        select(Tag.id).where(func.lower(Tag.name) == payload.name.lower()).limit(1)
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

    if next_name.lower() != tag.name.lower():
        dup = session.scalar(
            select(Tag.id)
            .where(func.lower(Tag.name) == next_name.lower(), Tag.id != tag_id)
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
