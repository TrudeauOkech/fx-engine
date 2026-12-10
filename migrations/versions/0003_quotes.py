"""Quotes"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003"
down_revision = "0002"

CURRENCIES = "('EUR', 'KES', 'NGN', 'USD')"


def upgrade() -> None:
    op.create_table(
        "quotes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "customer_id", sa.Uuid(), sa.ForeignKey("customers.id"), nullable=False
        ),
        sa.Column("source_currency", sa.String(3), nullable=False),
        sa.Column("destination_currency", sa.String(3), nullable=False),
        sa.Column("source_amount", sa.Numeric(20, 2), nullable=False),
        sa.Column("destination_amount", sa.Numeric(20, 2), nullable=False),
        sa.Column("effective_rate", sa.Numeric(24, 12), nullable=False),
        sa.Column("spread", sa.Numeric(), nullable=False),
        sa.Column("legs", JSONB(), nullable=False),
        sa.Column(
            "rate_snapshot_id",
            sa.Uuid(),
            sa.ForeignKey("rate_snapshots.id"),
            nullable=False,
        ),
        sa.Column("correlation_id", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "source_amount > 0 AND destination_amount > 0",
            name="ck_quotes_amounts_positive",
        ),
        sa.CheckConstraint(
            f"source_currency IN {CURRENCIES} AND destination_currency IN {CURRENCIES}"
            " AND source_currency <> destination_currency",
            name="ck_quotes_currencies",
        ),
    )


def downgrade() -> None:
    op.drop_table("quotes")
