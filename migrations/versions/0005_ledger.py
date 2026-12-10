"""Ledger"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    op.create_table(
        "ledger_entries",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("amount", sa.Numeric(20, 2), nullable=False),
        sa.Column("transaction_id", sa.Uuid(), sa.ForeignKey("transactions.id")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.clock_timestamp(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["customer_id", "currency"],
            ["balances.customer_id", "balances.currency"],
            name="fk_ledger_entries_balance",
        ),
        sa.CheckConstraint("amount <> 0", name="ck_ledger_entries_amount_non_zero"),
        sa.UniqueConstraint(
            "transaction_id", "currency", name="uq_ledger_entries_transaction_currency"
        ),
    )
    # Existing balances become opening entries, so the ledger adds up from the start.
    op.execute(
        "INSERT INTO ledger_entries (customer_id, currency, amount)"
        " SELECT customer_id, currency, amount FROM balances WHERE amount <> 0"
    )


def downgrade() -> None:
    op.drop_table("ledger_entries")
