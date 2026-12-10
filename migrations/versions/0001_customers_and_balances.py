"""Customers and balances"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    op.create_table(
        "customers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_table(
        "balances",
        sa.Column(
            "customer_id", sa.Uuid(), sa.ForeignKey("customers.id"), primary_key=True
        ),
        sa.Column("currency", sa.String(3), primary_key=True),
        sa.Column("amount", sa.Numeric(20, 2), nullable=False),
        sa.CheckConstraint("amount >= 0", name="ck_balances_amount_non_negative"),
        sa.CheckConstraint(
            "currency IN ('EUR', 'KES', 'NGN', 'USD')", name="ck_balances_currency"
        ),
    )


def downgrade() -> None:
    op.drop_table("balances")
    op.drop_table("customers")
