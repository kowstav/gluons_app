"""Structured facts beside a feed post, and which of its offered choices the owner took.

The version running before this migration ignores both columns, and both have safe defaults.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0026_feed_facts"
down_revision = "0025_app_devices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("notifications", sa.Column("facts", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False))
    op.add_column("notifications", sa.Column("chosen", sa.String(40), nullable=True))


def downgrade() -> None:
    op.drop_column("notifications", "chosen")
    op.drop_column("notifications", "facts")
