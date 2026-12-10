"""Rate source"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade() -> None:
    # Every snapshot so far came from the only source there was.
    op.add_column(
        "rate_snapshots",
        sa.Column(
            "source", sa.String(64), nullable=False, server_default="open.er-api.com"
        ),
    )
    op.alter_column("rate_snapshots", "source", server_default=None)


def downgrade() -> None:
    op.drop_column("rate_snapshots", "source")
