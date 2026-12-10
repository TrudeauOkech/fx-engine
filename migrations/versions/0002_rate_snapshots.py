"""Rate snapshots"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.create_table(
        "rate_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("provider_as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.clock_timestamp(),
            nullable=False,
        ),
        sa.Column("eur", sa.Numeric(24, 12), nullable=False),
        sa.Column("kes", sa.Numeric(24, 12), nullable=False),
        sa.Column("ngn", sa.Numeric(24, 12), nullable=False),
        sa.CheckConstraint(
            "eur > 0 AND kes > 0 AND ngn > 0", name="ck_rate_snapshots_positive"
        ),
        sa.UniqueConstraint("provider_as_of", name="uq_rate_snapshots_provider_as_of"),
    )


def downgrade() -> None:
    op.drop_table("rate_snapshots")
