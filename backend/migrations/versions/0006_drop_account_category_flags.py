"""Drop account.include_in_net_worth and category.exclude_from_totals.

Downgrade restores both columns at their server defaults (1 and 0), not at the values each row
had before the upgrade.

Revision ID: 0006_drop_account_category_flags
Revises: 0005_transactions_asset_and_amount
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.ledger import install_ledger_triggers_for_current_schema

revision: str = "0006_drop_account_category_flags"
down_revision: str | Sequence[str] | None = "0005_transactions_asset_and_amount"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (table, flag column, server default, column the flag follows)
_FLAG_COLUMNS: tuple[tuple[str, str, str, str], ...] = (
    ("account", "include_in_net_worth", "1", "archived_at"),
    ("category", "exclude_from_totals", "0", "name"),
)

# SQLAlchemy cannot reflect expression indexes on SQLite, so a batch rebuild would silently lose
# them. They are dropped before the rebuild and recreated after it.
_EXPRESSION_INDEXES: dict[str, tuple[tuple[str, list[str | sa.TextClause]], ...]] = {
    "category": (("uq_category_group_id_name_lower", ["group_id", sa.text("LOWER(name)")]),),
}

# Every table holding a foreign key into or out of a rebuilt table. account holds none of its
# own, so only its referencing tables are checked.
_FOREIGN_KEY_CHECKED_TABLES = ("category", "holding", "transaction")


def _begin_revision_transaction(bind: sa.Connection) -> None:
    """Run this whole revision, including Alembic's version stamp, in one SQLite transaction."""
    if not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN IMMEDIATE")


def _set_flag_columns(bind: sa.Connection, *, present: bool) -> None:
    """Rebuild account and category with or without their flag column, preserving every row.

    Batch mode recreates each table and copies its rows. Dropping the old table relies on foreign
    key enforcement being off (env.py never enables it): `holding` and `transaction` reference
    these tables.
    """
    if bind.exec_driver_sql("PRAGMA foreign_keys").scalar():
        raise RuntimeError("Rebuilding account and category requires PRAGMA foreign_keys=OFF")
    for table_name, column_name, server_default, follows in _FLAG_COLUMNS:
        inspector = sa.inspect(bind)
        existing_columns = {col["name"] for col in inspector.get_columns(table_name)}
        if (column_name in existing_columns) == present:
            continue
        foreign_keys = inspector.get_foreign_keys(table_name)
        expression_indexes = _EXPRESSION_INDEXES.get(table_name, ())
        for index_name, _ in expression_indexes:
            op.drop_index(index_name, table_name=table_name)
        # resolve_fks=False stops reflection from also loading the referenced tables, whose
        # expression indexes it would warn about.
        with op.batch_alter_table(
            table_name, recreate="always", reflect_kwargs={"resolve_fks": False}
        ) as batch_op:
            if present:
                batch_op.add_column(
                    sa.Column(
                        column_name,
                        sa.Boolean(),
                        nullable=False,
                        server_default=sa.text(server_default),
                    ),
                    insert_after=follows,
                )
            else:
                batch_op.drop_column(column_name)
            # Reflected constraints arrive as an unordered set, so the rebuilt CREATE TABLE would
            # list them in a different order from run to run. Re-adding the foreign keys puts
            # them after the table's single CHECK constraint every time.
            for fk in foreign_keys:
                batch_op.drop_constraint(fk["name"], type_="foreignkey")
                batch_op.create_foreign_key(
                    fk["name"],
                    fk["referred_table"],
                    fk["constrained_columns"],
                    fk["referred_columns"],
                    **fk["options"],
                )
        for index_name, index_columns in expression_indexes:
            op.create_index(index_name, table_name, index_columns, unique=True)

    for table_name in _FOREIGN_KEY_CHECKED_TABLES:
        violations = bind.exec_driver_sql(f'PRAGMA foreign_key_check("{table_name}")').fetchall()
        if violations:
            raise RuntimeError(
                f"Foreign key violations after rebuilding account and category "
                f"({table_name}): {violations}"
            )


def upgrade() -> None:
    bind = op.get_bind()
    _begin_revision_transaction(bind)
    _set_flag_columns(bind, present=False)
    install_ledger_triggers_for_current_schema(bind)


def downgrade() -> None:
    bind = op.get_bind()
    _begin_revision_transaction(bind)
    _set_flag_columns(bind, present=True)
    install_ledger_triggers_for_current_schema(bind)
