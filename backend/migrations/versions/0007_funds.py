"""Add Funds settings and the allocation graph."""

from alembic import op

from app import models
from app.db import Base
from app.ledger import install_ledger_triggers_for_current_schema

revision = "0007_funds"
down_revision = "0006_drop_account_category_flags"

_TABLES = [
    models.Fund.__table__,
    models.AllocationPool.__table__,
    models.FundExcludedAccount.__table__,
    models.AllocationEdge.__table__,
]


def upgrade() -> None:
    bind = op.get_bind()
    if not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN IMMEDIATE")
    # Revision 0001 already creates these tables on fresh installs.
    Base.metadata.create_all(bind, tables=_TABLES, checkfirst=True)
    install_ledger_triggers_for_current_schema(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN IMMEDIATE")
    Base.metadata.drop_all(bind, tables=_TABLES)
    install_ledger_triggers_for_current_schema(bind)
