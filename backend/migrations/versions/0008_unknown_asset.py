"""Add Asset.is_unknown placeholder flag and constraints.

Revision ID: 0008_unknown_asset
Revises: 0007_funds
Create Date: 2026-12-17
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.ledger import install_ledger_triggers_for_current_schema

revision: str = "0008_unknown_asset"
down_revision: str | Sequence[str] | None = "0007_funds"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COPIED_COLUMNS = "id, name, symbol, notes, created_at, updated_at"

# Every table holding a foreign key referencing asset(id).
_FOREIGN_KEY_CHECKED_TABLES = ("asset_rate", "holding", "transaction", "allocation_edge")


def _asset_schema(*, with_unknown: bool) -> list[sa.SchemaItem]:
    items: list[sa.SchemaItem] = [
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=True),
    ]
    if with_unknown:
        items.append(
            sa.Column("is_unknown", sa.Boolean(), nullable=False, server_default=sa.text("0"))
        )
    items.extend(
        [
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("updated_at", sa.String(length=32), nullable=False),
            sa.UniqueConstraint("symbol", name="uq_asset_symbol"),
        ]
    )
    if with_unknown:
        items.append(
            sa.CheckConstraint(
                "NOT (is_unknown = 1 AND symbol IS NOT NULL)",
                name="ck_asset_unknown_no_symbol",
            )
        )
    return items


def _begin_revision_transaction(bind: sa.Connection) -> None:
    """Run this whole revision, including Alembic's version stamp, in one SQLite transaction."""
    if not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN IMMEDIATE")


def _set_unknown_column(bind: sa.Connection, *, present: bool) -> None:
    """Rebuild asset with or without is_unknown and its constraints, preserving every row.

    SQLite cannot add a table-level CHECK constraint via ALTER TABLE or drop a column named in
    one, so this follows SQLite's create-copy-drop-rename procedure. Dropping `asset` relies on
    foreign key enforcement being off (env.py never enables it): `asset_rate`, `holding`,
    `transaction`, and `allocation_edge` reference `asset.id`.
    """
    if bind.exec_driver_sql("PRAGMA foreign_keys").scalar():
        raise RuntimeError("Rebuilding asset requires PRAGMA foreign_keys=OFF")

    existing_columns = {col["name"] for col in sa.inspect(bind).get_columns("asset")}
    if ("is_unknown" in existing_columns) != present:
        tmp_name = "_rebuild_asset"
        op.create_table(tmp_name, *_asset_schema(with_unknown=present))
        op.execute(
            f"INSERT INTO {tmp_name} ({_COPIED_COLUMNS}) SELECT {_COPIED_COLUMNS} FROM asset"
        )
        op.drop_table("asset")
        op.rename_table(tmp_name, "asset")
        if present:
            op.create_index(
                "uq_asset_single_unknown",
                "asset",
                ["is_unknown"],
                unique=True,
                sqlite_where=sa.text("is_unknown = 1"),
            )

    for table_name in _FOREIGN_KEY_CHECKED_TABLES:
        violations = bind.exec_driver_sql(f'PRAGMA foreign_key_check("{table_name}")').fetchall()
        if violations:
            raise RuntimeError(
                f"Foreign key violations after rebuilding asset ({table_name}): {violations}"
            )


def upgrade() -> None:
    bind = op.get_bind()
    _begin_revision_transaction(bind)
    _set_unknown_column(bind, present=True)
    install_ledger_triggers_for_current_schema(bind)


def downgrade() -> None:
    bind = op.get_bind()
    _begin_revision_transaction(bind)
    _set_unknown_column(bind, present=False)
    install_ledger_triggers_for_current_schema(bind)
