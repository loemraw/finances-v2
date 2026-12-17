"""Replace transaction currency/amount_cents with asset_id and exact decimal amount.

Revision ID: 0005_transactions_asset_and_amount
Revises: 0004_asset_rates_and_base_asset
Create Date: 2026-12-17
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.ledger import install_ledger_triggers_for_current_schema
from app.money import cents_to_canonical_amount, decimal_to_cents
from app.validation import ISO_CURRENCY_RE, in_int64_range, utc_now_iso

revision: str = "0005_transactions_asset_and_amount"
down_revision: str | Sequence[str] | None = "0004_asset_rates_and_base_asset"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW_TX_COLUMNS: tuple[str, ...] = (
    "id",
    "account_id",
    "parent_transaction_id",
    "is_split_parent",
    "date",
    "asset_id",
    "amount",
    "payee",
    "note",
    "category_id",
    "status",
    "reviewed",
    "is_transfer",
    "transfer_transaction_id",
    "source",
    "deleted_at",
    "deleted_with_parent",
    "created_at",
    "updated_at",
)

_LEGACY_TX_COLUMNS: tuple[str, ...] = (
    "id",
    "account_id",
    "parent_transaction_id",
    "is_split_parent",
    "date",
    "amount_cents",
    "currency",
    "payee",
    "note",
    "category_id",
    "status",
    "reviewed",
    "is_transfer",
    "transfer_transaction_id",
    "source",
    "deleted_at",
    "deleted_with_parent",
    "created_at",
    "updated_at",
)

_SHARED_TX_INDEXES: tuple[tuple[str, list[str]], ...] = (
    ("ix_transaction_category_id", ["category_id"]),
    ("ix_transaction_deleted_at", ["deleted_at"]),
    ("ix_transaction_account_date_id", ["account_id", "date", "id"]),
    ("ix_transaction_date_id", ["date", "id"]),
    ("ix_transaction_parent_deleted", ["parent_transaction_id", "deleted_at"]),
)

_NEW_TX_INDEXES: tuple[tuple[str, list[str]], ...] = (
    ("ix_transaction_asset_id", ["asset_id"]),
    *_SHARED_TX_INDEXES,
)


def _transaction_schema(*, legacy: bool) -> list[sa.SchemaItem]:
    if legacy:
        value_columns: list[sa.Column] = [
            sa.Column("amount_cents", sa.Integer(), nullable=False),
            sa.Column(
                "currency", sa.String(length=3), nullable=False, server_default=sa.text("'USD'")
            ),
        ]
        extra_fks: list[sa.ForeignKeyConstraint] = []
    else:
        value_columns = [
            sa.Column("asset_id", sa.Integer(), nullable=False),
            sa.Column("amount", sa.Text(), nullable=False),
        ]
        extra_fks = [
            sa.ForeignKeyConstraint(["asset_id"], ["asset.id"], name="fk_transaction_asset_id"),
        ]

    return [
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("parent_transaction_id", sa.Integer(), nullable=True),
        sa.Column(
            "is_split_parent",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("date", sa.String(length=10), nullable=False),
        *value_columns,
        sa.Column("payee", sa.String(length=160), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("category_id", sa.Integer(), nullable=True),
        sa.Column(
            "status", sa.String(length=16), nullable=False, server_default=sa.text("'cleared'")
        ),
        sa.Column("reviewed", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("is_transfer", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("transfer_transaction_id", sa.Integer(), nullable=True),
        sa.Column(
            "source", sa.String(length=32), nullable=False, server_default=sa.text("'manual'")
        ),
        sa.Column("deleted_at", sa.String(length=32), nullable=True),
        sa.Column(
            "deleted_with_parent",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.Column("updated_at", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["account.id"], name="fk_transaction_account_id"),
        sa.ForeignKeyConstraint(
            ["parent_transaction_id"],
            ["transaction.id"],
            name="fk_transaction_parent_transaction_id",
        ),
        *extra_fks,
        sa.ForeignKeyConstraint(
            ["category_id"], ["category.id"], name="fk_transaction_category_id"
        ),
        sa.ForeignKeyConstraint(
            ["transfer_transaction_id"],
            ["transaction.id"],
            name="fk_transaction_transfer_transaction_id",
        ),
        sa.UniqueConstraint(
            "transfer_transaction_id", name="uq_transaction_transfer_transaction_id"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'cleared', 'reconciled')", name="ck_transaction_status"
        ),
        sa.CheckConstraint(
            "NOT (is_split_parent = 1 AND parent_transaction_id IS NOT NULL)",
            name="ck_transaction_split_depth",
        ),
        sa.CheckConstraint(
            "NOT (is_split_parent = 1 AND category_id IS NOT NULL)",
            name="ck_transaction_split_parent_no_category",
        ),
        sa.CheckConstraint(
            "NOT (is_split_parent = 1 AND is_transfer = 1)",
            name="ck_transaction_split_parent_no_transfer",
        ),
        sa.CheckConstraint(
            "NOT (is_transfer = 1 AND category_id IS NOT NULL)",
            name="ck_transaction_transfer_no_category",
        ),
        sa.CheckConstraint(
            "transfer_transaction_id IS NULL OR is_transfer = 1",
            name="ck_transaction_transfer_link_requires_flag",
        ),
        sa.CheckConstraint(
            "transfer_transaction_id IS NULL OR transfer_transaction_id != id",
            name="ck_transaction_no_self_transfer",
        ),
        sa.CheckConstraint(
            "parent_transaction_id IS NULL OR parent_transaction_id != id",
            name="ck_transaction_no_self_parent",
        ),
        sa.CheckConstraint(
            "deleted_with_parent = 0 "
            "OR (parent_transaction_id IS NOT NULL AND deleted_at IS NOT NULL)",
            name="ck_transaction_deleted_with_parent",
        ),
    ]


def _begin_revision_transaction(bind: sa.Connection) -> None:
    """Run this whole revision, including Alembic's version stamp, in one SQLite transaction."""
    if not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN IMMEDIATE")


def _check_transaction_foreign_keys(bind: sa.Connection) -> None:
    for table_name in ("transaction", "transaction_tag"):
        violations = bind.exec_driver_sql(f'PRAGMA foreign_key_check("{table_name}")').fetchall()
        if violations:
            raise RuntimeError(
                f"Foreign key violations after rebuilding transaction ({table_name}): {violations}"
            )


def upgrade() -> None:
    bind = op.get_bind()
    _begin_revision_transaction(bind)

    existing_columns = {col["name"] for col in sa.inspect(bind).get_columns("transaction")}
    if (
        "asset_id" in existing_columns
        and "amount" in existing_columns
        and "currency" not in existing_columns
        and "amount_cents" not in existing_columns
    ):
        install_ledger_triggers_for_current_schema(bind)
        return

    if bind.exec_driver_sql("PRAGMA foreign_keys").scalar():
        raise RuntimeError("Rebuilding transaction table requires PRAGMA foreign_keys=OFF")

    tx_rows = bind.execute(
        sa.text('SELECT id, amount_cents, currency FROM "transaction" ORDER BY id ASC')
    ).fetchall()

    if tx_rows:
        op.add_column("transaction", sa.Column("asset_id", sa.Integer(), nullable=True))
        op.add_column("transaction", sa.Column("amount", sa.Text(), nullable=True))
        install_ledger_triggers_for_current_schema(bind)

        now = utc_now_iso()
        parent_id = bind.execute(sa.text("SELECT MAX(id) FROM ledger_commit")).scalar_one_or_none()
        commit_id = int(
            bind.execute(
                sa.text(
                    "INSERT INTO ledger_commit "
                    "(parent_id, created_at, actor, reason, metadata_json) "
                    "VALUES (:parent_id, :created_at, :actor, :reason, :metadata_json) "
                    "RETURNING id"
                ),
                {
                    "parent_id": parent_id,
                    "created_at": now,
                    "actor": "migration",
                    "reason": "Convert transactions to asset_id and exact decimal amount",
                    "metadata_json": '{"migration": "0005_transactions_asset_and_amount"}',
                },
            ).scalar_one()
        )
        bind.execute(
            sa.text(
                "INSERT INTO _ledger_active_commit (singleton, commit_id) VALUES (1, :commit_id)"
            ),
            {"commit_id": commit_id},
        )

        asset_id_by_symbol: dict[str, int] = {
            str(sym): int(aid)
            for aid, sym in bind.execute(
                sa.text("SELECT id, symbol FROM asset WHERE symbol IS NOT NULL")
            ).fetchall()
        }
        for code in sorted({str(row[2]) for row in tx_rows}):
            if code not in asset_id_by_symbol:
                new_asset_id = int(
                    bind.execute(
                        sa.text(
                            "INSERT INTO asset (name, symbol, notes, created_at, updated_at) "
                            "VALUES (:name, :symbol, NULL, :created_at, :updated_at) "
                            "RETURNING id"
                        ),
                        {
                            "name": code,
                            "symbol": code,
                            "created_at": now,
                            "updated_at": now,
                        },
                    ).scalar_one()
                )
                asset_id_by_symbol[code] = new_asset_id

        updates = [
            {
                "id": int(tx_id),
                "asset_id": asset_id_by_symbol[str(ccy)],
                "amount": cents_to_canonical_amount(int(cents)),
            }
            for tx_id, cents, ccy in tx_rows
        ]
        bind.execute(
            sa.text(
                'UPDATE "transaction" SET asset_id = :asset_id, amount = :amount WHERE id = :id'
            ),
            updates,
        )
        bind.execute(sa.text("DELETE FROM _ledger_active_commit WHERE singleton = 1"))

    tmp_name = "_rebuild_transaction"
    op.create_table(tmp_name, *_transaction_schema(legacy=False))
    if tx_rows:
        copied = ", ".join(_NEW_TX_COLUMNS)
        op.execute(f'INSERT INTO {tmp_name} ({copied}) SELECT {copied} FROM "transaction"')
    op.drop_table("transaction")
    op.rename_table(tmp_name, "transaction")
    for index_name, index_columns in _NEW_TX_INDEXES:
        op.create_index(index_name, "transaction", index_columns, unique=False)

    _check_transaction_foreign_keys(bind)
    install_ledger_triggers_for_current_schema(bind)


def downgrade() -> None:
    bind = op.get_bind()
    _begin_revision_transaction(bind)

    existing_columns = {col["name"] for col in sa.inspect(bind).get_columns("transaction")}
    if (
        "currency" in existing_columns
        and "amount_cents" in existing_columns
        and "asset_id" not in existing_columns
        and "amount" not in existing_columns
    ):
        install_ledger_triggers_for_current_schema(bind)
        return

    if bind.exec_driver_sql("PRAGMA foreign_keys").scalar():
        raise RuntimeError("Rebuilding transaction table requires PRAGMA foreign_keys=OFF")

    tmp_name = "_rebuild_transaction"
    op.create_table(tmp_name, *_transaction_schema(legacy=True))

    rows = bind.execute(
        sa.text(
            "SELECT t.id, t.account_id, t.parent_transaction_id, t.is_split_parent, t.date, "
            "t.amount, a.symbol, t.payee, t.note, t.category_id, t.status, t.reviewed, "
            "t.is_transfer, t.transfer_transaction_id, t.source, t.deleted_at, "
            "t.deleted_with_parent, t.created_at, t.updated_at "
            'FROM "transaction" AS t LEFT JOIN asset AS a ON a.id = t.asset_id '
            "ORDER BY t.id ASC"
        )
    ).fetchall()

    if rows:
        insert_cols = ", ".join(_LEGACY_TX_COLUMNS)
        insert_params = ", ".join(f":{col}" for col in _LEGACY_TX_COLUMNS)
        payloads = []
        for row in rows:
            raw_sym = row[6]
            currency = (
                str(raw_sym)
                if isinstance(raw_sym, str) and ISO_CURRENCY_RE.fullmatch(raw_sym)
                else "USD"
            )
            amount_cents = decimal_to_cents(str(row[5]))
            if not in_int64_range(amount_cents):
                raise RuntimeError(
                    f"Cannot downgrade transaction {row[0]}: amount {row[5]!r} "
                    f"({amount_cents} cents) is out of 64-bit signed integer range"
                )
            payloads.append(
                {
                    "id": row[0],
                    "account_id": row[1],
                    "parent_transaction_id": row[2],
                    "is_split_parent": row[3],
                    "date": row[4],
                    "amount_cents": amount_cents,
                    "currency": currency,
                    "payee": row[7],
                    "note": row[8],
                    "category_id": row[9],
                    "status": row[10],
                    "reviewed": row[11],
                    "is_transfer": row[12],
                    "transfer_transaction_id": row[13],
                    "source": row[14],
                    "deleted_at": row[15],
                    "deleted_with_parent": row[16],
                    "created_at": row[17],
                    "updated_at": row[18],
                }
            )
        bind.execute(
            sa.text(f"INSERT INTO {tmp_name} ({insert_cols}) VALUES ({insert_params})"),
            payloads,
        )

    op.drop_table("transaction")
    op.rename_table(tmp_name, "transaction")
    for index_name, index_columns in _SHARED_TX_INDEXES:
        op.create_index(index_name, "transaction", index_columns, unique=False)

    _check_transaction_foreign_keys(bind)
    install_ledger_triggers_for_current_schema(bind)
