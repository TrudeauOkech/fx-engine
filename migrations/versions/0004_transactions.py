"""Transactions"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    op.add_column("quotes", sa.Column("executed_at", sa.DateTime(timezone=True)))
    op.create_table(
        "transactions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("quote_id", sa.Uuid(), sa.ForeignKey("quotes.id"), nullable=False),
        sa.Column(
            "customer_id", sa.Uuid(), sa.ForeignKey("customers.id"), nullable=False
        ),
        sa.Column("idempotency_key", sa.String(255), nullable=False),
        sa.Column("source_currency", sa.String(3), nullable=False),
        sa.Column("destination_currency", sa.String(3), nullable=False),
        sa.Column("source_amount", sa.Numeric(20, 2), nullable=False),
        sa.Column("destination_amount", sa.Numeric(20, 2), nullable=False),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("quote_id", name="uq_transactions_quote_id"),
        sa.UniqueConstraint(
            "customer_id",
            "idempotency_key",
            name="uq_transactions_customer_id_idempotency_key",
        ),
    )


def downgrade() -> None:
    op.drop_table("transactions")
    op.drop_column("quotes", "executed_at")
