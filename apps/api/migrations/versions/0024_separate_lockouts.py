"""Count wrong authenticator codes apart from wrong passwords.

Both columns have safe defaults, so the version running before this migration keeps working.
"""
import sqlalchemy as sa
from alembic import op

revision = "0024_separate_lockouts"
down_revision = "0023_provider_webhooks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("failed_codes", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("users", sa.Column("codes_locked_until", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("users", "codes_locked_until")
    op.drop_column("users", "failed_codes")
